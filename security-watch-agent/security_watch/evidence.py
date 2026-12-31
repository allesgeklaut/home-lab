"""Append-only evidence ledger.

The model never gets to define provenance. Every evidence ID and URL in a
report must resolve to a result that this ledger recorded from an actual
search backend call in the same run/turn. Search attempts also record the
validated component attribution used for coverage checks.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Literal, Sequence
from urllib.parse import urlsplit

from pydantic import HttpUrl, ValidationError

MAX_URL_CHARS = 2048
MAX_TITLE_CHARS = 200
MAX_SNIPPET_CHARS = 600
MAX_QUERY_CHARS = 400
MAX_ERROR_CHARS = 300


@dataclass(frozen=True)
class SearchResult:
    """One result returned by a search backend."""

    title: str
    url: str
    snippet: str = ""


@dataclass(frozen=True)
class EvidenceItem:
    evidence_id: str
    query: str
    title: str
    url: str
    snippet: str

    def as_dict(self) -> dict[str, str]:
        return {
            "evidence_id": self.evidence_id,
            "query": self.query,
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
        }


@dataclass
class SearchAttempt:
    query: str
    outcome: Literal["evidence", "empty", "error"]
    component_id: str | None = None
    evidence_ids: list[str] = field(default_factory=list)
    error: str | None = None
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def as_dict(self) -> dict[str, object]:
        return {
            "query": self.query,
            "outcome": self.outcome,
            "component_id": self.component_id,
            "evidence_ids": list(self.evidence_ids),
            "error": self.error,
            "at": self.at,
        }


def clean_text(value: object, limit: int) -> str:
    """Collapse whitespace and bound a string for prompts, state, and errors."""

    if value is None:
        return ""
    text = " ".join(str(value).replace("\x00", " ").split())
    return text[:limit]


def normalize_url(raw: object) -> str | None:
    """Return the canonical Pydantic ``HttpUrl`` string, or None.

    The ledger and the report schema use the same ``HttpUrl`` normalization, so
    IDNA hosts, percent-encoded paths, dot segments, and default ports compare
    identically. Security guards run before and after canonicalization:
    http(s) only, no credentials, non-empty host, valid port, and bounded
    length. Invalid values are rejected rather than repaired.
    """

    if not isinstance(raw, str):
        return None
    candidate = raw.strip()
    if not candidate or len(candidate) > MAX_URL_CHARS:
        return None

    # Pre-canonicalization guards. Keep these independent of HttpUrl so a
    # malformed value such as ``https:///path`` cannot be reinterpreted as a
    # host, and credentials are never normalized into an acceptable URL.
    try:
        parts = urlsplit(candidate)
        if parts.scheme.lower() not in {"http", "https"}:
            return None
        if not parts.hostname or parts.username or parts.password:
            return None
        _ = parts.port
    except ValueError:
        return None

    try:
        parsed = HttpUrl(candidate)
    except (ValidationError, ValueError, TypeError):
        return None

    # Post-canonicalization guards.
    if parsed.scheme not in {"http", "https"}:
        return None
    if not parsed.host or parsed.username or parsed.password:
        return None
    canonical = str(parsed)
    if len(canonical) > MAX_URL_CHARS:
        return None
    return canonical


class EvidenceLedger:
    """Per-run search evidence reconstructed from the runner's events log.

    The ledger is the only provenance source: every evidence ID and URL in a
    report must resolve to a result recorded here, and attempts record the
    component attribution used for coverage checks.
    """

    def __init__(self) -> None:
        self._evidence: dict[str, EvidenceItem] = {}
        self._by_url: dict[str, str] = {}
        self._receipt_advisories: dict[str, set[str]] = {}
        self._receipt_errors: set[str] = set()
        self.attempts: list[SearchAttempt] = []
        self.successful_calls = 0
        self.empty_calls = 0
        self.failed_calls = 0
        self._lock = threading.RLock()

    @property
    def calls(self) -> int:
        """Completed search attempts, including empty and failed ones."""
        with self._lock:
            return len(self.attempts)

    @property
    def evidence(self) -> tuple[EvidenceItem, ...]:
        with self._lock:
            return tuple(
                sorted(self._evidence.values(), key=lambda item: int(item.evidence_id[1:]))
            )

    @property
    def evidence_ids(self) -> set[str]:
        with self._lock:
            return set(self._evidence)

    def get(self, evidence_id: str) -> EvidenceItem | None:
        with self._lock:
            return self._evidence.get(evidence_id)

    def urls_for(self, evidence_ids: Iterable[str]) -> set[str]:
        with self._lock:
            return {
                self._evidence[evidence_id].url
                for evidence_id in evidence_ids
                if evidence_id in self._evidence
            }

    def record_success(
        self,
        query: str,
        results: Sequence[SearchResult],
        *,
        component_id: str | None = None,
    ) -> list[EvidenceItem]:
        """Record one completed search call.

        The runner validator's reconstruction calls this for every search in
        the events log; tests use it directly.
        """

        with self._lock:
            return self._record_success_locked(
                query,
                results,
                component_id=component_id,
            )

    def _record_success_locked(
        self,
        query: str,
        results: Sequence[SearchResult],
        *,
        component_id: str | None = None,
    ) -> list[EvidenceItem]:
        """Record one backend call that returned without raising.

        Invalid result URLs are ignored. Repeated URLs reuse their evidence ID
        so the model sees one stable citation per source.
        """

        query_text = clean_text(query, MAX_QUERY_CHARS)
        recorded: list[EvidenceItem] = []
        seen_recorded: set[str] = set()
        for result in results:
            url = normalize_url(result.url)
            if url is None:
                continue
            existing_id = self._by_url.get(url)
            if existing_id is not None:
                if existing_id not in seen_recorded:
                    recorded.append(self._evidence[existing_id])
                    seen_recorded.add(existing_id)
                continue
            evidence_id = f"E{len(self._evidence) + 1}"
            item = EvidenceItem(
                evidence_id=evidence_id,
                query=query_text,
                title=clean_text(result.title, MAX_TITLE_CHARS) or urlsplit(url).hostname or url,
                url=url,
                snippet=clean_text(result.snippet, MAX_SNIPPET_CHARS),
            )
            self._evidence[evidence_id] = item
            self._by_url[url] = evidence_id
            recorded.append(item)
            seen_recorded.add(evidence_id)

        if recorded:
            self.successful_calls += 1
            outcome: Literal["evidence", "empty"] = "evidence"
        else:
            self.empty_calls += 1
            outcome = "empty"
        self.attempts.append(
            SearchAttempt(
                query=query_text,
                outcome=outcome,
                component_id=component_id,
                evidence_ids=[item.evidence_id for item in recorded],
            )
        )
        return recorded

    def record_failure(
        self,
        query: str,
        error: object,
        *,
        component_id: str | None = None,
    ) -> None:
        """Record a failed call directly, without a reservation."""

        with self._lock:
            self._record_failure_locked(query, error, component_id=component_id)

    def record_receipt(
        self,
        component_id: str,
        advisory_id: str,
        url: str,
        summary: str = "",
        quiet: bool = False,
    ) -> None:
        """Record one collector advisory receipt as evidence.

        A quiet one (no fix, not exploited or serious) can be cited but does
        not have to be accounted for.

        Receipts are deterministic collector facts, not search results: they
        join the evidence-id and URL maps so report citations resolve to them
        like any other evidence, but they are never search attempts and do not
        affect the call counters or search-attributed component coverage.
        """

        with self._lock:
            if not quiet:
                self._receipt_advisories.setdefault(advisory_id, set()).add(component_id)
            self._record_source(url, f"collector receipt: {clean_text(advisory_id, 150)}", advisory_id, summary)

    def record_fetch(self, url: str) -> None:
        """A fetched page is citable without counting it as another search."""
        with self._lock:
            self._record_source(url, "webfetch", "", "")

    def _record_source(self, url: str, query: str, title: str, summary: str) -> None:
        canonical = normalize_url(url)
        if canonical is None:
            return
        if canonical in self._by_url:
            return
        evidence_id = f"E{len(self._evidence) + 1}"
        item = EvidenceItem(
            evidence_id=evidence_id,
            query=query,
            title=clean_text(title, MAX_TITLE_CHARS) or urlsplit(canonical).hostname or canonical,
            url=canonical,
            snippet=clean_text(summary, MAX_SNIPPET_CHARS),
        )
        self._evidence[evidence_id] = item
        self._by_url[canonical] = evidence_id

    @property
    def receipt_component_ids(self) -> set[str]:
        """Components with at least one recorded advisory receipt."""

        with self._lock:
            return {
                component_id
                for components in self._receipt_advisories.values()
                for component_id in components
            }

    def receipt_advisories(self) -> dict[str, set[str]]:
        """Advisory id -> component ids for every recorded receipt."""

        with self._lock:
            return {
                advisory_id: set(components)
                for advisory_id, components in self._receipt_advisories.items()
            }

    def record_receipt_error(self, component_id: str) -> None:
        """Record a failed collector receipt lookup for the component."""

        with self._lock:
            self._receipt_errors.add(component_id)

    @property
    def receipt_error_component_ids(self) -> set[str]:
        """Components whose collector receipt lookup failed."""

        with self._lock:
            return set(self._receipt_errors)

    def _record_failure_locked(
        self,
        query: str,
        error: object,
        *,
        component_id: str | None = None,
    ) -> None:
        self.failed_calls += 1
        self.attempts.append(
            SearchAttempt(
                query=clean_text(query, MAX_QUERY_CHARS),
                outcome="error",
                component_id=component_id,
                error=clean_text(error, MAX_ERROR_CHARS) or "search failed",
            )
        )

    @property
    def successful_component_ids(self) -> set[str]:
        """Components with at least one evidence-bearing search attempt.

        This is a mechanical record that a search was made for the component.
        It does not prove that the component is unaffected or that an advisory
        applies to the deployed build, configuration, or code path.
        """

        with self._lock:
            return {
                attempt.component_id
                for attempt in self.attempts
                if attempt.outcome == "evidence" and attempt.component_id
            }
