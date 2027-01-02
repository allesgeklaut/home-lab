"""The bounded copy of the facts that the model reads.

A lookup can return hundreds of advisories for one package, and reading them
all leaves the model no room to work. Everything that checks the model's work
keeps the full facts; this copy only shows what to look at, and its size stays
capped whatever the lookups return. Instances of one package in one release
share one list, so a flaw is read once however often it is installed.
"""

from __future__ import annotations

import re

from .groups import SERIOUS
from .identity import advisory_ids

ROWS_PER_LIST = 8
CITED_ROWS_PER_LIST = 12
ROW_BUDGET = 24_000  # characters of advisory rows, shared by all lists
ROW_LIMIT = 220

NOTE = (
    "Instances name their list under 'packages'. Advisory lines are: reference, id, "
    "details; a reference holds for every instance of that list. 'no_fix_yet' counts "
    "distribution flaws without a fix that are neither exploited nor rated high by "
    "the distribution: they need no finding. 'more' counts others not shown. Look any up with review_status "
    "source_filter=<advisory or instance id>. A flaw not shown here is not thereby fixed."
)


def _row(advisory: dict) -> str:
    text = f"{advisory['ref']} {advisory['id']}"
    for label, field in (("fixed", "fixed_version"), ("affected", "affected_versions")):
        value = advisory.get(field)
        if value and value != "not stated":
            text += f" {label} {value}"
    if advisory.get("exploited"):
        text += " exploited"
    if advisory.get("priority") in SERIOUS:
        text += f" rated {advisory['priority']}"
    if advisory.get("summary"):
        text += f" | {advisory['summary']}"
    return text[:ROW_LIMIT]


def _rank(advisory: dict, wanted: set[str]) -> tuple:
    """Malware, cited or exploited, then fixable, serious, described and newest."""
    number = re.search(r"CVE-(\d{4})-(\d+)", advisory["id"])
    year, serial = (int(part) for part in number.groups()) if number else (9999, 0)
    return (
        # A malicious release carries no rating or fix; it must not be cut.
        not advisory["id"].startswith("MAL-"),
        not advisory_ids(advisory["id"], advisory.get("flaw")) & wanted,
        advisory.get("fix") != "available",
        advisory.get("priority") not in SERIOUS,
        not advisory.get("summary"),
        -year,
        -serial,
    )


def model_facts(facts: dict, standing: list[dict]) -> dict:
    """Compact annotated facts; ``standing`` items keep their advisories in view."""
    cited: dict[str, set[str]] = {}
    for item in standing:
        cited.setdefault(item["component_id"], set()).update(
            advisory_ids(item.get("advisory"), item.get("title"))
        )
    components: dict[str, dict] = {}
    quiet: dict[str, list[str]] = {}
    lists: dict[str, dict] = {}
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
        if not advisories:
            continue
        key = cid
        if entry.get("package"):
            key = f"{entry['package']} {entry.get('version')} ({entry.get('release')})"
        view["package"] = key
        shared = lists.setdefault(key, {"instances": [], "rows": {}, "wanted": set()})
        shared["instances"].append(cid)
        shared["wanted"] |= cited.get(cid, set()) | {cve.upper() for cve in exploited}
        # Listed as exploited whatever the product filter made of the name.
        for row in advisories:
            if row.get("exploited"):
                shared["wanted"] |= advisory_ids(row["id"], row.get("flaw"))
        for row in advisories:
            shared["rows"].setdefault(row["id"], row)

    queues: dict[str, list[str]] = {}
    pinned: dict[str, int] = {}
    silent: dict[str, int] = {}
    for key, shared in lists.items():
        wanted = shared["wanted"]
        listed = [
            row for row in shared["rows"].values()
            if not row.get("quiet") or advisory_ids(row["id"], row.get("flaw")) & wanted
        ]
        listed.sort(key=lambda row: _rank(row, wanted))
        # The same flaw from a second database is one line, the best ranked.
        unique = {}
        for row in listed:
            unique.setdefault(row.get("flaw", row["id"]), row)
        silent[key] = len(
            {row.get("flaw", row["id"]) for row in shared["rows"].values()} - set(unique)
        )
        listed = list(unique.values())
        queues[key] = [_row(row) for row in listed]
        malware = [row["id"].startswith("MAL-") for row in listed]
        cited_rows = sum(
            bool(advisory_ids(row["id"], row.get("flaw")) & wanted) for row in listed
        )
        pinned[key] = sum(malware) + min(cited_rows, CITED_ROWS_PER_LIST)

    # Cited rows and one row per list always show; the rest share the budget
    # one rank at a time, so no package crowds out the others.
    shown = {key: rows[: max(1, pinned[key])] for key, rows in queues.items()}
    spent = sum(len(row) for rows in shown.values() for row in rows)
    for position in range(1, ROWS_PER_LIST):
        for key, rows in queues.items():
            if position >= len(rows) or len(shown[key]) != position:
                continue
            if spent + len(rows[position]) > ROW_BUDGET:
                continue
            shown[key].append(rows[position])
            spent += len(rows[position])

    packages: dict[str, dict] = {}
    for key, shared in lists.items():
        packages[key] = {"instances": shared["instances"], "advisories": shown[key]}
        if len(queues[key]) > len(shown[key]):
            packages[key]["more"] = len(queues[key]) - len(shown[key])
        if silent[key]:
            packages[key]["no_fix_yet"] = silent[key]

    return {
        "note": NOTE,
        "attention": facts["attention"],
        "packages": packages,
        "components": components,
        "nothing_to_show": quiet,
    }
