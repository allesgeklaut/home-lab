"""Canonical finding identity derived from advisory identifiers."""

from __future__ import annotations

import re

ADVISORY_TOKEN = re.compile(
    r"\b(?:GHSA-[0-9A-Za-z]{4}-[0-9A-Za-z]{4}-[0-9A-Za-z]{4}|CVE-\d{4}-\d{4,})\b",
    re.IGNORECASE,
)


# Models copy the review's own W numbers into titles. They change every run.
_REVIEW_PREFIX = re.compile(
    r"^\s*(?:standing\s+)?W\d+(?:\s*/\s*W\d+)*"
    r"(?:\s+(?:still affected|reconfirmed)(?:\s+\d{4}-\d{2}-\d{2})?)?\s*:\s*",
    re.IGNORECASE,
)


def clean_title(title: str) -> str:
    return _REVIEW_PREFIX.sub("", title)


def advisory_ids(*texts: str | None) -> set[str]:
    """Upper-cased GHSA/CVE identifiers found in the given texts."""

    identifiers: set[str] = set()
    for text in texts:
        if text:
            identifiers.update(
                match.group(0).upper() for match in ADVISORY_TOKEN.finditer(text)
            )
    return identifiers


def finding_key(component_id: str, title: str, advisory: str | None = None) -> str:
    """Stable identity: component plus its advisory identifiers.

    Titles are re-worded between runs; advisory identifiers are not. GHSA wins
    over CVE so a finding keeps its identity when a report cites both one day
    and only the GHSA the next. Findings without identifiers fall back to the
    title, matching the pre-identity behaviour.
    """

    identifiers = advisory_ids(advisory, title)
    ghsa = sorted(value for value in identifiers if value.startswith("GHSA-"))
    cve = sorted(value for value in identifiers if value.startswith("CVE-"))
    if ghsa:
        return component_id + ":" + "+".join(ghsa)
    if cve:
        return component_id + ":" + "+".join(cve)
    return component_id + ":" + title
