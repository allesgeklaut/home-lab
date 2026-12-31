"""What code can tell without the model: waiting fixes and repeated entries."""

from __future__ import annotations

import re

from .groups import SERIOUS, version_key
from .identity import advisory_ids

NOTICE_LINES = 4
NOT_RECHECKED = " (not rechecked)"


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
            group["flaws"].add(row.get("flaw", row["id"]))
            group["fixed"].add(row["fixed_version"])
            if row.get("priority") in SERIOUS:
                group["serious"].add(row.get("flaw", row["id"]))
    return [
        {
            "package": package,
            "release": release,
            "version": version,
            "instances": sorted(group["instances"]),
            "flaws": len(group["flaws"]),
            "serious": len(group["serious"]),
            "fixed_versions": sorted(group["fixed"], key=version_key)[-3:],
            "update_waiting": bool(group["instances"] & installable),
        }
        for (package, release, version), group in sorted(groups.items())
    ]


def fix_keys(facts: dict, stored: set[str]) -> set[str]:
    """Instance and flaw pairs with a fix; what was not read today is kept."""
    keys = set()
    for key in stored:
        entry = facts["components"].get(key.split("|", 1)[0])
        # An unread host, a failed lookup or an unread record proves nothing.
        if (
            entry is None
            or entry.get("receipt_status") not in {"affected", "clean"}
            or any("fix" not in row for row in entry.get("advisories") or [])
        ):
            keys.add(key)
    for cid, entry in facts["components"].items():
        keys |= {
            f"{cid}|{row.get('flaw', row['id'])}"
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
    """Show one entry where several instances report the same flaws and fix.

    Each entry was written about one instance, so a merged one keeps none of
    them as its own: titles are listed, and what differs is named per instance.
    """
    groups: list[list[dict]] = []
    seen: dict[tuple, list[dict]] = {}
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
            finding["title"].endswith(NOT_RECHECKED),
        )
        if ids and key in seen:
            seen[key].append(finding)
            continue
        groups.append([finding])
        if ids:
            seen[key] = groups[-1]
    return [_merged(group) if len(group) > 1 else group[0] for group in groups]


def _merged(group: list[dict]) -> dict:
    names = list(dict.fromkeys(finding["component"] for finding in group))
    ids = sorted(advisory_ids(group[0]["advisory"]))
    label = ", ".join(ids[:3]) + (f" +{len(ids) - 3} more" if len(ids) > 3 else "")
    where = f"{len(names)} components" if len(names) > 1 else names[0]
    mark = NOT_RECHECKED if group[0]["title"].endswith(NOT_RECHECKED) else ""
    titles = list(dict.fromkeys(finding["title"] for finding in group))

    def per_instance(field: str) -> str:
        values: dict[str, list[str]] = {}
        for finding in group:
            values.setdefault(finding[field], []).append(finding["component"])
        if len(values) == 1:
            return group[0][field]
        return "; ".join(
            f"{', '.join(dict.fromkeys(owners))}: {value}"
            for value, owners in values.items()
        )

    return {
        **group[0],
        "component": ", ".join(names),
        "components": names,
        "title": f"{label} on {where}{mark}",
        "reason": "Reported as: " + " | ".join(titles) + ". " + per_instance("reason"),
        "action": per_instance("action"),
        "installed_version": per_instance("installed_version"),
        "affected_versions": per_instance("affected_versions"),
        "fixed_version": per_instance("fixed_version"),
        "sources": list(dict.fromkeys(url for f in group for url in f["sources"]))[:8],
    }
