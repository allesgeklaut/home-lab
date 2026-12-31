"""What code can tell without the model: waiting fixes and repeated entries."""

from __future__ import annotations

import re

from .groups import SERIOUS
from .identity import advisory_ids

NOTICE_LINES = 4


def package_updates(facts: dict, installable: frozenset) -> list[dict]:
    """One entry per package and release with a fix for a listed flaw."""
    groups: dict[tuple, dict] = {}
    for cid, entry in facts["components"].items():
        for row in entry.get("advisories") or []:
            if row.get("fix") != "available" or not entry.get("package"):
                continue
            key = (entry["package"], entry.get("release"), entry.get("version"))
            group = groups.setdefault(
                key, {"instances": set(), "flaws": set(), "serious": set(), "fixed": set()}
            )
            group["instances"].add(cid)
            group["flaws"].add(row["id"])
            group["fixed"].add(row["fixed_version"])
            if row.get("priority") in SERIOUS:
                group["serious"].add(row["id"])
    return [
        {
            "package": package,
            "release": release,
            "version": version,
            "instances": sorted(group["instances"]),
            "flaws": len(group["flaws"]),
            "serious": len(group["serious"]),
            "fixed_versions": sorted(group["fixed"], key=_numbers)[-3:],
            "update_waiting": bool(group["instances"] & installable),
        }
        for (package, release, version), group in sorted(groups.items())
    ]


def _numbers(version: str) -> list[int]:
    return [int(part) for part in re.findall(r"\d+", version)]


def fix_keys(facts: dict, stored: set[str]) -> set[str]:
    """Instance and flaw pairs with a fix; a failed lookup keeps what was known."""
    keys = set()
    for cid, entry in facts["components"].items():
        if entry.get("receipt_status") == "error":
            keys |= {key for key in stored if key.startswith(cid + "|")}
        keys |= {
            f"{cid}|{row['id']}"
            for row in entry.get("advisories") or []
            if row.get("fix") == "available"
        }
    return keys


def fix_notices(updates: list[dict], new_keys: set[str]) -> list[str]:
    lines = []
    for update in updates:
        count = len(
            {key.split("|", 1)[1] for key in new_keys if key.split("|", 1)[0] in update["instances"]}
        )
        if count:
            lines.append(
                f"New fix: {update['package']} ({update['release']}), {count} flaw(s) "
                f"on {', '.join(update['instances'][:3])}"
            )
    return _capped(lines, "package(s) with new fixes")


def urgent_notices(items: list[dict]) -> list[str]:
    lines = [
        f"Now act now: {item['component_id']} — {item['title'][:100]}" for item in items
    ]
    return _capped(lines, "item(s) now act now")


def _capped(lines: list[str], what: str) -> list[str]:
    if len(lines) <= NOTICE_LINES:
        return lines
    return lines[:NOTICE_LINES] + [f"+ {len(lines) - NOTICE_LINES} more {what} in the report."]


def merge_findings(findings: list[dict]) -> list[dict]:
    """Show one entry where several instances report the same flaws and fix."""
    merged: list[dict] = []
    seen: dict[tuple, dict] = {}
    for finding in findings:
        ids = frozenset(advisory_ids(finding["advisory"]))
        release = re.search(r"\d+(?:\.\d+)+", finding["fixed_version"])
        key = (
            ids,
            release[0] if release else "",
            finding["priority"],
            finding["status"],
            finding.get("severity"),
            finding["exploited"],
        )
        first = seen.get(key) if ids else None
        if first is None:
            entry = dict(finding)
            merged.append(entry)
            if ids:
                seen[key] = entry
            continue
        names = first.setdefault("components", [first["component"]])
        if finding["component"] not in names:
            names.append(finding["component"])
        first["component"] = ", ".join(names)
        first["sources"] = list(dict.fromkeys([*first["sources"], *finding["sources"]]))[:8]
    return merged
