"""Facts about a package in one release, shared by every instance of it.

A distribution flaw with no fix yet cannot be acted on. Unless it is exploited
or rated high it stays "quiet": still cited by open items and still citable,
but not something the model has to report or account for.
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


def version_key(version: str) -> list[int]:
    """Numeric order for upstream versions such as PyPI releases."""
    return [int(part) for part in re.findall(r"\d+", version)]


def flaw_id(identifier: str, detail: dict) -> str:
    """One name for a flaw that several databases list under their own ids."""
    names = [identifier, *(a for a in detail.get("aliases") or [] if isinstance(a, str))]
    for prefix in ("CVE-", "GHSA-"):
        found = sorted(name for name in names if name.startswith(prefix))
        if found:
            return found[0]
    return identifier


def for_release(
    row: dict, detail: dict, ecosystem: str, package: str, installed: str = ""
) -> dict:
    """The advisory row with the fix that applies to this package release."""
    releases = detail.get("releases")
    if not isinstance(releases, dict):
        return row
    info = releases.get(release_key(ecosystem, package))
    if not isinstance(info, dict):
        # The record does not list this release: undecided, so never quiet.
        return dict(row, fix="unknown", fixed_version="not stated", affected_versions="not stated")
    fixed = str(info.get("fixed") or "")[:120]
    if ecosystem in {"PyPI", "npm"} and installed:
        # Several release branches can each have a fix: name the nearest one up.
        later = [
            value for value in info.get("fixes") or [fixed] if value
            if version_key(value) > version_key(installed)
        ]
        if later:
            fixed = min(later, key=version_key)[:120]
        elif fixed:
            # Only fixes below the installed version: none of them helps.
            return dict(
                row,
                fix="unknown",
                priority=str(info.get("priority") or "")[:20],
                fixed_version="not stated",
                affected_versions="not stated",
            )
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
        and not advisory_ids(row.get("id"), row.get("flaw")) & exploited
    )


def notable(entry: dict) -> bool:
    """Whether any listed advisory needs the model's attention."""
    return any(not row.get("quiet") for row in entry.get("advisories") or [])
