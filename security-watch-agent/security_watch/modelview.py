"""The bounded copy of the facts that the model reads.

A lookup can return hundreds of advisories for one package, and reading them
all leaves the model no room to work. Everything that checks the model's work
keeps the full facts; this copy only shows what to look at, and its size stays
capped whatever the lookups return.
"""

from __future__ import annotations

import re

from .identity import advisory_ids

ROWS_PER_INSTANCE = 8
CITED_ROWS_PER_INSTANCE = 12
ROW_BUDGET = 24_000  # characters of advisory rows, shared by all instances
ROW_LIMIT = 220

NOTE = (
    "Advisory lines are: reference, id, details. Only some are shown per instance; "
    "'more' counts the rest. Look any up with review_status source_filter=<advisory "
    "or instance id>. An advisory that is not shown here is not thereby fixed."
)


def _row(advisory: dict) -> str:
    text = f"{advisory['ref']} {advisory['id']}"
    for label, field in (("fixed", "fixed_version"), ("affected", "affected_versions")):
        value = advisory.get(field)
        if value and value != "not stated":
            text += f" {label} {value}"
    if advisory.get("summary"):
        text += f" | {advisory['summary']}"
    return text[:ROW_LIMIT]


def _rank(advisory: dict, wanted: set[str]) -> tuple:
    """Cited or exploited first, then those with details, then the newest."""
    detailed = bool(advisory.get("summary")) or advisory.get("fixed_version", "not stated") != "not stated"
    number = re.search(r"CVE-(\d{4})-(\d+)", advisory["id"])
    year, serial = (int(part) for part in number.groups()) if number else (9999, 0)
    return (not advisory_ids(advisory["id"]) & wanted, not detailed, -year, -serial)


def model_facts(facts: dict, standing: list[dict]) -> dict:
    """Compact annotated facts; ``standing`` items keep their advisories in view."""
    cited: dict[str, set[str]] = {}
    for item in standing:
        cited.setdefault(item["component_id"], set()).update(
            advisory_ids(item.get("advisory"), item.get("title"))
        )
    components: dict[str, dict] = {}
    quiet: dict[str, list[str]] = {}
    queues: dict[str, list[str]] = {}
    pinned: dict[str, int] = {}
    for cid, entry in facts["components"].items():
        status = entry.get("receipt_status")
        advisories = entry.get("advisories") or []
        exploited = sorted({row["cve"] for row in entry.get("kev") or [] if row.get("cve")})
        view: dict = {"status": status}
        flags = [name for name in ("new", "changed", "due") if entry.get(name)]
        if flags:
            view["flags"] = flags
        if entry.get("receipt_error"):
            view["error"] = str(entry["receipt_error"])[:160]
        for name in ("image", "upstream"):
            if entry.get(name):
                view[name] = entry[name]
        if exploited:
            view["exploited"] = exploited[:10]
        if len(view) == 1 and not advisories:
            quiet.setdefault(str(status), []).append(cid)
            continue
        components[cid] = view
        if advisories:
            wanted = cited.get(cid, set()) | {cve.upper() for cve in exploited}
            ranked = sorted(advisories, key=lambda row: _rank(row, wanted))
            queues[cid] = [_row(row) for row in ranked]
            pinned[cid] = min(
                sum(bool(advisory_ids(row["id"]) & wanted) for row in ranked),
                CITED_ROWS_PER_INSTANCE,
            )

    # Cited rows and one row per affected instance always show; the rest share
    # the budget one rank at a time, so no package crowds out the others.
    shown = {cid: rows[: max(1, pinned[cid])] for cid, rows in queues.items()}
    spent = sum(len(row) for rows in shown.values() for row in rows)
    for position in range(1, ROWS_PER_INSTANCE):
        for cid, rows in queues.items():
            if position >= len(rows) or len(shown[cid]) != position:
                continue
            if spent + len(rows[position]) > ROW_BUDGET:
                continue
            shown[cid].append(rows[position])
            spent += len(rows[position])
    for cid, rows in queues.items():
        components[cid]["advisories"] = shown[cid]
        if len(rows) > len(shown[cid]):
            components[cid]["more"] = len(rows) - len(shown[cid])

    return {
        "note": NOTE,
        "attention": facts["attention"],
        "components": components,
        "nothing_to_show": quiet,
    }
