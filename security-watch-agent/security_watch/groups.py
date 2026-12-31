"""Facts about a package in one release, shared by every instance of it.

A flaw with no fix yet cannot be acted on. Unless it is exploited or rated
high it stays "quiet": still cited by open items and still citable, but not
something the model has to report or account for.
"""

from __future__ import annotations

import re

from .identity import advisory_ids

SERIOUS = {"high", "critical"}


def release_key(ecosystem: str, name: str) -> str:
    """The collector's join key for one package in one release."""
    if ecosystem == "PyPI":
        name = re.sub(r"[-_.]+", "-", name).lower()
    return f"{ecosystem}|{name}"


def for_release(row: dict, detail: dict, ecosystem: str, package: str) -> dict:
    """The advisory row with the fix that applies to this package release."""
    releases = detail.get("releases")
    if not isinstance(releases, dict):
        return row
    info = releases.get(release_key(ecosystem, package))
    if not isinstance(info, dict):
        # The record does not list this release: undecided, so never quiet.
        return dict(row, fix="unknown", fixed_version="not stated", affected_versions="not stated")
    fixed = str(info.get("fixed") or "")[:120]
    return dict(
        row,
        fix="available" if fixed else "none",
        priority=str(info.get("priority") or "")[:20],
        fixed_version=fixed or "not stated",
        affected_versions=f"< {fixed}" if fixed else "not stated",
    )


def is_quiet(row: dict, exploited: set[str]) -> bool:
    return (
        row.get("fix") == "none"
        and row.get("priority") not in SERIOUS
        and not advisory_ids(row.get("id")) & exploited
    )


def notable(entry: dict) -> bool:
    """Whether any listed advisory needs the model's attention."""
    return any(not row.get("quiet") for row in entry.get("advisories") or [])
