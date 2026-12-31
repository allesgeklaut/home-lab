"""Offline validation of a report written by the in-process SDK runner.

The runner logs every SDK event to JSONL. This module rebuilds the evidence
ledger from those events, rebinds model evidence IDs to ledger IDs by cited
URL, and applies the same report contract as the local prototype.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from .evidence import EvidenceLedger, SearchResult, normalize_url
from .identity import advisory_ids
from .inventory import InventoryError, load_inventory
from .models import Finding, Inventory, ReportOverview, SecurityReport
from .validation import ReportValidationError, validate_report

RESEARCH_FILE = "research.jsonl"

_GENERIC_TERMS = frozenset(
    {
        "app",
        "api",
        "client",
        "container",
        "image",
        "library",
        "node",
        "npm",
        "package",
        "proxy",
        "pypi",
        "python",
        "server",
        "service",
        "the",
        "web",
    }
)
_URL = r"https?://(?:[^()\s]|\([^()\s]*\))+"
_HEADING_LINK = re.compile(rf"^##\s+\[([^\]]+)\]\(({_URL})\)", re.MULTILINE)
_MARKDOWN_LINK = re.compile(rf"\[([^\]]*)\]\(({_URL})\)")


class InputError(ValueError):
    """An input file is unreadable or does not match its schema."""


class ReportInputError(InputError):
    """The report was read but its contents are invalid."""


@dataclass
class Reconstruction:
    ledger: EvidenceLedger = field(default_factory=EvidenceLedger)
    attempted: int = 0
    successful: int = 0
    unattributed: int = 0
    no_result_urls: int = 0
    successful_queries: list[str] = field(default_factory=list)
    embedded: set[str] = field(default_factory=set)
    # Retain separate occurrences of the same URL with their original attribution.
    search_results: dict[str, list[tuple[str | None, SearchResult]]] = field(default_factory=dict)
    fetched_advisories: dict[tuple[str, str], set[str]] = field(default_factory=dict)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m security_watch.runner_validate",
        description=(
            "Validate runner research.jsonl or a final report.json against its inventory, rebuilding "
            "the evidence ledger from the runner's events log."
        ),
    )
    parser.add_argument("--report", required=True, help="research.jsonl or report.json path")
    parser.add_argument("--inventory", required=True, help="sanitized inventory JSON path")
    parser.add_argument("--events", help="runner events JSONL path (optional)")
    parser.add_argument(
        "--facts",
        help="facts.json path: records collector advisory receipts and the attention list",
    )
    return parser


def _validation_summary(error: ValidationError) -> str:
    parts: list[str] = []
    for item in error.errors():
        location = ".".join(str(part) for part in item.get("loc", ())) or "<root>"
        parts.append(f"{location}: {item.get('msg', 'invalid value')}")
    return "; ".join(parts)


def _load_report(path: Path) -> SecurityReport:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise InputError(f"cannot read report: {error.strerror or error}") from None
    except UnicodeDecodeError:
        raise ReportInputError("report is not valid UTF-8") from None
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise ReportInputError(f"report is not valid JSON: {error}") from None
    if not isinstance(raw, dict):
        raise ReportInputError("report must be a JSON object")
    try:
        return SecurityReport.model_validate(raw)
    except ValidationError as error:
        raise ReportInputError(
            f"report does not match SecurityReport: {_validation_summary(error)}"
        ) from None


def _deduplicate_sources(record: dict) -> None:
    sources = record.get("sources")
    if isinstance(sources, list) and all(isinstance(url, str) for url in sources):
        record["sources"] = list(dict.fromkeys(normalize_url(url) or url for url in sources))


def _load_research(path: Path, inventory: Inventory) -> tuple[SecurityReport, list[int]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise InputError(f"cannot read research file: {error.strerror or error}") from None
    except UnicodeDecodeError as error:
        line = error.object[:error.start].count(b"\n") + 1
        raise ReportInputError(f"research line {line}: invalid UTF-8") from None

    versions = {component.id: component.version for component in inventory.components}
    overview = None
    findings: list[Finding] = []
    finding_lines: list[int] = []
    checked: dict[str, None] = {}
    errors = []
    for line, text_line in enumerate(text.split("\n"), 1):
        if not text_line.strip():
            continue
        try:
            record = json.loads(text_line)
        except ValueError as error:
            errors.append(f"research line {line}: invalid JSON ({error})")
            continue
        if not isinstance(record, dict):
            errors.append(f"research line {line}: expected a JSON object")
            continue

        kind = record.pop("type", None)
        try:
            if kind == "overview":
                if overview is not None:
                    raise ReportInputError(f"research line {line}: duplicate overview")
                _deduplicate_sources(record)
                overview = ReportOverview.model_validate(record)
            elif kind == "finding":
                if {"installed_version", "evidence_ids"} & record.keys():
                    raise ReportInputError(
                        f"research line {line}: omit installed_version and evidence_ids; "
                        "Python fills them"
                    )
                _deduplicate_sources(record)
                finding = Finding.model_validate(record)
                if finding.component_id not in versions:
                    raise ReportInputError(
                        f"research line {line}: unknown component ID {finding.component_id}"
                    )
                finding.installed_version = versions[finding.component_id]
                findings.append(finding)
                finding_lines.append(line)
            elif kind == "coverage":
                ids = record.get("checked_component_ids")
                if record.keys() != {"checked_component_ids"} or not isinstance(ids, list):
                    raise ReportInputError(
                        f"research line {line}: coverage requires a checked_component_ids list"
                    )
                for component_id in ids:
                    if not isinstance(component_id, str) or component_id not in versions:
                        raise ReportInputError(f"research line {line}: unknown checked component ID")
                    checked[component_id] = None
            else:
                raise ReportInputError(f"research line {line}: expected finding, coverage, or overview")
        except ValidationError as error:
            errors.append(f"research line {line}: {_validation_summary(error)}")
        except ReportInputError as error:
            errors.append(str(error))

    if overview is None:
        errors.append("research is missing an overview record")
    if errors:
        raise ReportInputError("; ".join(errors))
    assert overview is not None
    report = overview.model_dump()
    report["sources"] = list(dict.fromkeys(
        overview.sources + [url for finding in findings for url in finding.sources]
    ))
    report["findings"] = findings
    report["checked_component_ids"] = list(checked)
    try:
        return SecurityReport.model_validate(report), finding_lines
    except ValidationError as error:
        raise ReportInputError(f"assembled report: {_validation_summary(error)}") from None


def _load_candidate(path: Path, inventory: Inventory) -> tuple[SecurityReport, list[int] | None]:
    if path.suffix == ".jsonl":
        return _load_research(path, inventory)
    return _load_report(path), None


def _load_events(path: Path) -> list[dict[str, object]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise InputError(f"cannot read events log: {error.strerror or error}") from None
    except UnicodeDecodeError:
        raise InputError("events log is not valid UTF-8") from None

    lines = text.splitlines()
    last = max((index for index, line in enumerate(lines) if line.strip()), default=-1)
    events: list[dict[str, object]] = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            if index == last:
                break
            raise InputError(f"events log line {index + 1} is not valid JSON") from None
        if not isinstance(event, dict):
            if index == last:
                break
            raise InputError(f"events log line {index + 1} is not a JSON object")
        events.append(event)
    return events


def _text_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        item["text"]
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("text"), str)
    )


def _results(text: str) -> list[SearchResult]:
    # When headings delineate primary results, links in snippets are only
    # research leads. Preserve the legacy unheaded provider format.
    headings = list(_HEADING_LINK.finditer(text))
    matches = headings or list(_MARKDOWN_LINK.finditer(text))
    results: list[SearchResult] = []
    seen: set[str] = set()
    for index, match in enumerate(matches):
        title, raw_url = match.groups()
        url = normalize_url(raw_url)
        if url is None or url in seen:
            continue
        seen.add(url)
        # Keep each primary result's own excerpt for offline fix verification.
        snippet = ""
        if headings:
            end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
            snippet = text[match.end() : end].strip()
        results.append(SearchResult(title=title.strip(), url=url, snippet=snippet))
    return results


def _query_from_input(data: dict[str, object]) -> str | None:
    value = data.get("input")
    if isinstance(value, dict):
        query = value.get("query")
        if isinstance(query, str) and query.strip():
            return query.strip()
    return None


def _query_from_text(data: dict[str, object]) -> str | None:
    value = data.get("text")
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    if isinstance(parsed, dict):
        query = parsed.get("query")
        if isinstance(query, str) and query.strip():
            return query.strip()
    return None


def _words(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.lower()).split())


def _component_terms(inventory: Inventory) -> dict[str, set[str]]:
    terms: dict[str, set[str]] = {}
    owners: dict[str, set[str]] = defaultdict(set)
    for component in inventory.components:
        normalized = {_words(component.id), _words(component.name)} - {""}
        terms[component.id] = normalized
        for term in normalized:
            for token in term.split():
                if len(token) >= 4 and token not in _GENERIC_TERMS:
                    owners[token].add(component.id)
    for component in inventory.components:
        terms[component.id].update(
            token for token, ids in owners.items() if ids == {component.id}
        )
    return terms


def _attribute(
    query: str,
    inventory: Inventory,
    terms: dict[str, set[str]],
) -> str | None:
    text = f" {_words(query)} "
    best: str | None = None
    best_length = 0
    tied = False
    for component in inventory.components:
        length = max(
            (len(term) for term in terms[component.id] if f" {term} " in text),
            default=0,
        )
        if length == 0:
            continue
        if length > best_length:
            best = component.id
            best_length = length
            tied = False
        elif length == best_length:
            tied = True
    return None if tied else best


# How review.ts words a search it refused; such a call never reached the web.
_BUDGET_REFUSAL = "Search budget used up"


def _reconstruct(
    events: list[dict[str, object]],
    inventory: Inventory,
) -> Reconstruction:
    started: dict[str, str] = {}
    fetched_urls = {}
    queries: dict[str, str] = {}
    refused: set[str] = set()

    for event in events:
        kind = event.get("type")
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        call_id = data.get("id")
        if not isinstance(call_id, str):
            continue

        if kind == "session.tool.failed":
            error = data.get("error")
            if isinstance(error, dict) and str(error.get("message", "")).startswith(_BUDGET_REFUSAL):
                refused.add(call_id)
            continue

        if kind == "session.tool.input.started":
            name = data.get("name")
            if isinstance(name, str):
                started[call_id] = name

        if kind == "session.tool.called" and started.get(call_id) == "webfetch":
            inputs = data.get("input")
            if isinstance(inputs, dict) and (url := normalize_url(inputs.get("url"))):
                fetched_urls[call_id] = url
        query = _query_from_input(data)
        if query is None and kind == "session.tool.input.ended":
            query = _query_from_text(data)
        if query is not None:
            queries.setdefault(call_id, query)

    terms = _component_terms(inventory)
    websearch_ids = [
        call_id for call_id, name in started.items()
        if name == "websearch" and call_id not in refused
    ]
    components = {
        call_id: _attribute(queries.get(call_id, ""), inventory, terms)
        for call_id in websearch_ids
    }
    reconstruction = Reconstruction(
        attempted=len(websearch_ids),
        unattributed=sum(
            component_id is None for component_id in components.values()
        ),
    )

    # Evidence IDs follow result order, which is the order the agent observed.
    recorded: set[str] = set()
    for event in events:
        if event.get("type") != "session.tool.success":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            continue
        call_id = data.get("id")
        if not isinstance(call_id, str) or call_id in recorded:
            continue
        if call_id in fetched_urls:
            url = fetched_urls[call_id]
            reconstruction.ledger.record_fetch(url)
            # Ignore caller-supplied query strings, fragments and the SDK citation footer.
            page = _text_content(data.get("content")).partition("\nEligible primary results (")[0]
            target = urlsplit(url)
            source = f"{target.hostname} {target.path}"
            owner = _attribute(source, inventory, terms) or _attribute(page, inventory, terms)
            if owner:
                reconstruction.fetched_advisories[owner, url] = advisory_ids(source, page)
            continue
        if call_id not in components:
            continue

        recorded.add(call_id)
        reconstruction.successful += 1
        query = queries.get(call_id, "")
        reconstruction.successful_queries.append(query)
        text = _text_content(data.get("content"))
        results = _results(text)
        for result in results:
            reconstruction.search_results.setdefault(result.url, []).append(
                (components[call_id], result)
            )
        if _HEADING_LINK.search(text):
            reconstruction.embedded.update(
                url for _, raw in _MARKDOWN_LINK.findall(text)
                if (url := normalize_url(raw)) is not None
            )
        if not results:
            reconstruction.no_result_urls += 1
        reconstruction.ledger.record_success(
            query,
            results,
            component_id=components[call_id],
        )

    for call_id in websearch_ids:
        if call_id in recorded:
            continue
        reconstruction.ledger.record_failure(
            queries.get(call_id, ""),
            "no successful websearch event recorded",
            component_id=components[call_id],
        )
    return reconstruction


def _load_facts(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise InputError(f"cannot read facts: {error.strerror or error}") from None
    except UnicodeDecodeError:
        raise InputError("facts is not valid UTF-8") from None
    try:
        facts = json.loads(text)
    except ValueError as error:
        raise InputError(f"facts is not valid JSON: {error}") from None
    if not isinstance(facts, dict):
        raise InputError("facts must be a JSON object")
    return facts


def record_facts_receipts(ledger: EvidenceLedger, facts: dict[str, object]) -> list[str]:
    """Record collector advisory receipts from facts into the ledger.

    Advisory receipts and failed lookups (receipt_status "error") are both
    recorded; the report gate holds findings or disclosures for either.
    Returns the research-required component ids. Facts are orchestrator-built
    deterministic input, so malformed receipts fail loudly instead of being
    skipped: a silently missing receipt would weaken the report gate.
    """

    if not isinstance(facts, dict):
        raise InputError("facts must be a JSON object")
    components = facts.get("components")
    if not isinstance(components, dict):
        raise InputError("facts components must be a JSON object")
    for component_id, entry in components.items():
        if not isinstance(component_id, str) or not component_id or not isinstance(entry, dict):
            raise InputError("facts components are invalid")
        if entry.get("receipt_status") == "error":
            ledger.record_receipt_error(component_id)
            continue
        advisories = entry.get("advisories")
        if advisories is None:
            continue
        if not isinstance(advisories, list):
            raise InputError("facts advisory receipts must be a list")
        for advisory in advisories:
            if not isinstance(advisory, dict):
                raise InputError("facts advisory receipts are invalid")
            identifier = advisory.get("id")
            url = advisory.get("url")
            if not isinstance(identifier, str) or not identifier:
                raise InputError("facts advisory receipts are invalid")
            if not isinstance(url, str) or not url:
                raise InputError("facts advisory receipts are invalid")
            summary = advisory.get("summary")
            ledger.record_receipt(
                component_id,
                identifier,
                url,
                summary if isinstance(summary, str) else "",
                quiet=bool(advisory.get("quiet")),
            )
    required = facts.get("attention")
    if required is None:
        required = []
    if not isinstance(required, list) or not all(
        isinstance(item, str) and item for item in required
    ):
        raise InputError("facts attention must be a list of instance ids")
    return list(required)


def _derive_ids(sources: list[object], by_url: dict[str, str]) -> list[str] | None:
    """Return ledger IDs for the cited URLs the ledger saw, or None if none.

    An unknown URL is skipped, not fatal: it stays in the sources untouched,
    so the contract rejects that unsupported citation by name instead of
    failing every citation over one bad URL.
    """

    ids: list[str] = []
    seen: set[str] = set()
    for source in sources:
        url = normalize_url(str(source))
        evidence_id = by_url.get(url) if url is not None else None
        if evidence_id is None or evidence_id in seen:
            continue
        seen.add(evidence_id)
        ids.append(evidence_id)
    return ids or None


def derive_evidence_ids(report: SecurityReport, ledger: EvidenceLedger) -> int:
    """Inject ledger-derived evidence IDs in place of any the model wrote.

    IDs are a pure function of cited URLs: every cited URL the ledger saw
    binds to its evidence entry, and any URL the ledger never saw stays in
    the sources untouched, so the contract rejects the unsupported citation
    by name. The returned count is the number of URL-backed IDs applied.
    """

    by_url: dict[str, str] = {}
    for item in ledger.evidence:
        by_url.setdefault(item.url, item.evidence_id)
    if not by_url:
        return 0

    derived = 0
    report_ids = _derive_ids(report.sources, by_url)
    if report_ids is not None:
        report.evidence_ids = report_ids
        derived += len(report_ids)
    for finding in report.findings:
        finding_ids = _derive_ids(finding.sources, by_url)
        if finding_ids is not None:
            finding.evidence_ids = finding_ids
            derived += len(finding_ids)
    return derived


def _degraded(events_supplied: bool, reconstruction: Reconstruction) -> list[str]:
    if not events_supplied:
        return [
            "no events log supplied; ledger URL provenance unavailable and "
            "URL-presence checks not performed"
        ]
    if reconstruction.successful == 0:
        return [
            "no successful websearch calls in events; ledger URL provenance "
            "unavailable and URL-presence checks not performed"
        ]
    if not reconstruction.ledger.evidence:
        return [
            "websearch results exposed no extractable URLs; "
            "URL-presence checks not performed"
        ]
    if reconstruction.no_result_urls:
        return [
            f"{reconstruction.no_result_urls} successful websearch call(s) "
            "exposed no extractable URLs; those results are absent from the ledger"
        ]
    return []


def _errors(error: ReportValidationError) -> list[str]:
    # validate_report joins its messages with "; " and a few templates contain
    # their own continuation after that separator.
    return [
        part
        for part in re.split(r"; (?!missing: |use inconclusive\b)", str(error))
        if part
    ]


def _input_error(error: object) -> int:
    print(f"error: {error}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    try:
        inventory = load_inventory(args.inventory)
    except InventoryError as error:
        return _input_error(error)

    try:
        report, finding_lines = _load_candidate(Path(args.report), inventory)
        events = None if args.events is None else _load_events(Path(args.events))
    except InputError as error:
        return _input_error(error)

    facts: dict[str, object] | None = None
    if args.facts is not None:
        try:
            facts = _load_facts(Path(args.facts))
        except InputError as error:
            return _input_error(error)

    reconstruction = (
        Reconstruction() if events is None else _reconstruct(events, inventory)
    )
    if facts is not None:
        try:
            record_facts_receipts(reconstruction.ledger, facts)
        except InputError as error:
            return _input_error(error)
    derived = derive_evidence_ids(report, reconstruction.ledger)
    try:
        validate_report(report, inventory, reconstruction.ledger, finding_lines=finding_lines)
        errors: list[str] = []
    except ReportValidationError as error:
        errors = _errors(error)

    payload = {
        "valid": not errors,
        "errors": errors,
        "searches_attempted": reconstruction.attempted,
        "searches_successful": reconstruction.successful,
        "evidence_entries": len(reconstruction.ledger.evidence),
        "derived_evidence_ids": derived,
        "unattributed_searches": reconstruction.unattributed,
        "degraded": _degraded(events is not None, reconstruction),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
