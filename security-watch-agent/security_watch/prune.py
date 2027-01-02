"""Close standing items that today's inventory and lookups already settle.

Every rule here is deterministic: it reads the collected inventory, the
advisory receipts and the public records of the cited CVEs, never model text
beyond the identifiers an item cites. An item no rule covers stays open for the
review session.
"""

from __future__ import annotations

import re
import subprocess

from .groups import release_key, version_key
from .identity import advisory_ids

DISTRO_RECORD = re.compile(r"\b(?:UBUNTU|DEBIAN)-CVE-\d{4}-\d{4,}\b", re.IGNORECASE)
CHECKED = {"affected", "clean"}
PYSEC = re.compile(r"\bPYSEC-\d{4}-\d+\b", re.IGNORECASE)
# An advisory field that is identifiers and nothing else.
ONLY_IDS = re.compile(
    r"(?:(?:(?:UBUNTU|DEBIAN)-)?CVE-\d{4}-\d{4,}|[\s,;/&+|]|\band\b)+", re.IGNORECASE
)
# A title about a distribution's list rather than about particular flaws.
CATCH_ALL = re.compile(r"\b(?:advisory|advisories|tracker)\b", re.IGNORECASE)
# A distribution's security notice: particular flaws that may not be listed yet.
NOTICE = re.compile(r"\b(?:DSA|DLA|USN)-\d+-\d+\b", re.IGNORECASE)
# Words that say an item covers more flaws than it names.
VAGUE = re.compile(
    r"\b(?:batch|family|multiple|several|various|numerous|many|dozens|others|more|further"
    r"|long|large|set|list|advisories|tracker)\b|\+\s*\d",
    re.IGNORECASE,
)
SEVERITIES = ("info", "low", "medium", "high", "critical")


def item_ids(item: dict) -> set[str]:
    """Identifiers an item is about; without any, the distro records it cites."""
    return advisory_ids(item.get("advisory"), item["title"]) or advisory_ids(
        *_records(item)
    )


def _records(item: dict) -> list[str]:
    return DISTRO_RECORD.findall(
        " ".join([item.get("advisory") or "", *item.get("sources", [])])
    )


def from_distro(item: dict, ids: set[str]) -> bool:
    """Whether every identifier came from a distro record.

    A CVE the distro never listed proves nothing by being absent.
    """
    return bool(ids) and ids <= advisory_ids(*_records(item))


def comparable(advisories: list[str]) -> bool:
    """A bare notice such as USN-1234-1 may cover identifiers it does not name."""
    return all(advisory_ids(row) for row in advisories)


def named_ids(item: dict) -> set[str]:
    """What the item is about, or nothing when it may cover more than it names.

    Closing on the identifiers of "CVE-... (+ 22 Dec kernel batch)" would drop
    the rest of the batch unchecked.
    """
    if not ONLY_IDS.fullmatch(item.get("advisory") or "") or VAGUE.search(item["title"]):
        return set()
    return advisory_ids(item.get("advisory"), item["title"])


def mentioned_ids(item: dict) -> set[str]:
    """Every identifier in the item's own text and cited records."""
    return advisory_ids(
        item.get("advisory"),
        item["title"],
        item.get("impact"),
        item.get("recommendation"),
        *_records(item),
    )


def _required_ids(item: dict, component) -> set[str]:
    """Identifiers that need a fix on record before the item can close.

    A kernel usually has no lookup to speak for it, so that is every one
    mentioned. For a package it is what the item is about, not its background.
    """
    if _is_kernel(component):
        return mentioned_ids(item)
    return named_ids(item) | advisory_ids(*_records(item))


def _cited_cves(item: dict, component) -> list[str]:
    """The CVEs an item closes on, or nothing when records cannot settle it."""
    if not named_ids(item):
        return []
    ids = _required_ids(item, component)
    if not all(value.startswith("CVE-") for value in ids):
        return []
    return sorted(ids)


def _is_kernel(component) -> bool:
    return component.id == "linux-kernel" or component.name.startswith("linux-image")


def _record_id(cve: str, component, entry) -> str | None:
    """Where this CVE is decided for this instance, if anywhere."""
    if _is_kernel(component):
        return cve
    if (
        component.ecosystem == "OS"
        and entry.get("receipt_status") in CHECKED
        and entry.get("package")
    ):
        distro = str(entry.get("release", "")).split(":")[0].upper()
        if distro in {"DEBIAN", "UBUNTU"}:
            return f"{distro}-{cve}"
    return None


def _record_ids(item, component, entry) -> list[str]:
    """Records to read: one for every CVE the item mentions."""
    if not named_ids(item):
        return []
    return [
        identifier
        for cve in sorted(mentioned_ids(item))
        if cve.startswith("CVE-")
        and (identifier := _record_id(cve, component, entry))
    ]


def _background_settled(item, component, entry, records) -> bool:
    """Flaws the text mentions beside those the item closes on.

    One announced today is absent from every lookup, so absence alone says
    nothing: it needs a record. A record that does not list this release is
    taken as background; one that does must show the fix installed.
    """
    for cve in mentioned_ids(item) - _required_ids(item, component):
        record = records.get(_record_id(cve, component, entry) or "")
        if record is None:
            return False
        if _is_kernel(component):
            if not _kernel_has_fix(component.version, record.get("kernel") or []):
                return False
            continue
        info = record.get("releases", {}).get(
            release_key(entry["release"], entry["package"])
        )
        if info and not _at_least(component.version, str(info.get("fixed") or "")):
            return False
    return True


def closure_ids(stored, inventory, facts) -> list[str]:
    """Records to fetch before pruning."""
    wanted = set()
    for item in stored.values():
        component = inventory.get_component(item["component_id"])
        if component is not None:
            entry = facts["components"].get(component.id) or {}
            wanted.update(_record_ids(item, component, entry))
    return sorted(wanted)


def _at_least(installed: str, fixed: str) -> bool:
    """Debian package version order; unreadable never counts as fixed."""
    # Raspberry Pi rebuilds: "+rpt2+deb13u6" would sort above Debian's "+deb13u7".
    installed = re.sub(r"\+rp[ti]\d+(?:\.\d+)*", "", installed)
    if not fixed or fixed.startswith("-") or installed.startswith("-"):
        return False
    try:
        result = subprocess.run(
            ["dpkg", "--compare-versions", installed, "ge", fixed],
            capture_output=True,
            timeout=10,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _kernel_has_fix(installed: str, ranges: list) -> bool:
    """Whether an upstream release is past every affected range that could hold it."""
    # Only a packaged kernel version: a board vendor's own numbering, such as
    # 26.11.10, says nothing about the kernel inside.
    match = re.match(r"(?:\d+:)?(\d+\.\d+\.\d+)-", installed)
    if not match or not ranges:
        return False
    version = version_key(match[1])
    fixes = [version_key(fixed) for _, fixed in ranges if fixed]
    if not fixes or version[0] > max(fix[0] for fix in fixes) + 1:
        return False
    for introduced, fixed in ranges:
        if version >= version_key(introduced) and (
            not fixed or version < version_key(fixed)
        ):
            return False
    return any(version >= fix for fix in fixes)


def _fixed_by_records(item, component, entry, records, listed):
    """The public record of every cited CVE puts the installed version past the fix.

    A lookup for this instance, where there is one, must not list any of them
    either: a package and its source package can number versions differently.
    """
    cves = _cited_cves(item, component)
    wanted = [_record_id(cve, component, entry) for cve in cves]
    if not wanted or not all(identifier in records for identifier in wanted):
        return None
    if listed is not None and (
        not comparable(listed) or mentioned_ids(item) & advisory_ids(*listed)
    ):
        return None
    for identifier in wanted:
        record = records[identifier]
        if _is_kernel(component):
            if not _kernel_has_fix(component.version, record.get("kernel") or []):
                return None
            continue
        info = record.get("releases", {}).get(
            release_key(entry["release"], entry["package"])
        )
        if not info or not _at_least(component.version, str(info.get("fixed") or "")):
            return None
    if not _background_settled(item, component, entry, records):
        return None
    return (
        f"Public records show {', '.join(cves)} fixed at or before the "
        f"installed version {component.version}."
    )


def runtime_package(inventory, component):
    """The PyPI package that is the same software as this container, if any."""
    if component is None or component.ecosystem != "container":
        return None
    package = inventory.get_component(f"{component.id}-{component.id}")
    if (
        package is not None
        and package.ecosystem == "PyPI"
        and package.version == component.version
    ):
        return package
    return None


class _Lookups:
    def __init__(self, inventory, facts):
        self.inventory = inventory
        self.rows = {}
        self.aliases = {}
        for component in inventory.components:
            entry = facts["components"].get(component.id) or {}
            if entry.get("receipt_status") in CHECKED:
                self.rows[component.id] = [a["id"] for a in entry["advisories"]]
                self.aliases[component.id] = {
                    a["id"].upper(): (a.get("flaw") or a["id"]).upper()
                    for a in entry["advisories"]
                }

    def flaws(self, component_id: str) -> dict[str, str]:
        """Listed advisory id -> the flaw it is a record of."""
        package = runtime_package(
            self.inventory, self.inventory.get_component(component_id)
        )
        return self.aliases.get(package.id if package else component_id, {})

    def advisories(self, component_id: str) -> list[str] | None:
        """Listed advisories, or None when no lookup speaks for the instance."""
        # A container has no receipt of its own; its runtime package speaks for it.
        package = runtime_package(
            self.inventory, self.inventory.get_component(component_id)
        )
        return self.rows.get(package.id if package else component_id)

    def siblings(self, component, advisory: str) -> list[str]:
        """Installed packages this advisory lists, in the same container."""
        owner = component.id.removesuffix("-" + component.name)
        packages = {
            other.name
            for other in self.inventory.components
            if other.ecosystem == "PyPI"
            and advisory in advisory_ids(*self.rows.get(other.id, []))
        }
        return [
            f"{owner}-{name}"
            for name in sorted(packages)
            if self.inventory.get_component(f"{owner}-{name}") is not None
        ]


def _uninstalled(item, inventory, aliases, complete):
    """Host kernel images and packages dpkg no longer reports as installed."""
    cid = item["component_id"]
    if not complete or inventory.get_component(cid) is not None:
        return None
    for alias in aliases:
        # The rest of that host's packages must have been read today.
        if not any(
            c.notes == "host package" and c.id.startswith(alias + "-")
            for c in inventory.components
        ):
            continue
        if cid.startswith(alias + "-linux-image-") or (
            item.get("ecosystem") == "OS" and cid.startswith(alias + "-")
        ):
            return "The package is no longer installed on this host."
    return None


def _unlisted(item, component, lookups, entry, records):
    listed = lookups.advisories(component.id)
    if listed is None:
        return None
    ids = item_ids(item)
    if component.ecosystem == "OS":
        # Only identifiers the item names itself: one record linked from a
        # "many advisories" item says nothing about the rest.
        ids = named_ids(item)
        if (
            from_distro(item, ids)
            and comparable(listed)
            and not mentioned_ids(item) & advisory_ids(*listed)
            and _background_settled(item, component, entry, records)
        ):
            return (
                "The distribution's advisory records no longer list "
                f"{', '.join(sorted(ids))} for installed version {component.version}."
            )
        return None
    if component.ecosystem not in {"PyPI", "container"}:
        return None
    named = ids | advisory_ids(*item.get("sources", []))
    if not named and not listed and item["status"] != "confirmed":
        return (
            "The item names no advisory, and today's lookup lists none for "
            f"installed version {component.version}."
        )
    # The cited GHSA stands in for a single CVE. Another instance must list it
    # today, which proves the database covers it for that package.
    cited = {
        value
        for value in advisory_ids(item.get("advisory"), *item.get("sources", []))
        if value.startswith("GHSA-")
    }
    if not cited or sum(value.startswith("CVE-") for value in ids) > 1:
        return None
    for advisory in cited:
        siblings = lookups.siblings(component, advisory)
        checked = [lookups.rows.get(sibling) for sibling in siblings]
        if not checked or any(rows is None for rows in checked):
            return None
        if any(advisory in advisory_ids(*rows) for rows in checked):
            return None
    return (
        f"Today's lookup lists {', '.join(sorted(cited))} for older versions, "
        "not for the version installed in this container."
    )


def _restated(item, others, flaws):
    """A package item without identifiers of its own that others now cover.

    It names its flaws only in its text and sources, so matching by advisory
    and title never pairs it with the item that took them over. It is redundant
    once the others name every flaw it mentions and every flaw today's lookup
    lists for the instance.

    Only an entry that cites nothing but advisory records qualifies: anything
    else, such as an incident report, may stand for a separate problem.
    """

    def named(*texts):
        found = advisory_ids(*texts)
        found |= {m.upper() for text in texts for m in PYSEC.findall(text or "")}
        return {flaws.get(identifier, identifier) for identifier in found}

    sources = item.get("sources", [])
    if not sources or not all(advisory_ids(s) or PYSEC.search(s) for s in sources):
        return None
    keepers = [
        o
        for o in others
        if advisory_ids(o.get("advisory"), o["title"])
        # A confirmed problem does not turn into a merely possible one.
        and (item["status"] != "confirmed" or o["status"] == "confirmed")
    ]
    covered = set()
    for other in keepers:
        covered |= named(other.get("advisory"), other["title"])
    mentioned = named(
        item["title"],
        item.get("impact"),
        item.get("recommendation"),
        *sources,
    )
    if mentioned and mentioned | set(flaws.values()) <= covered:
        return keepers[0]
    return None


def _superseded(item, others, component, lookups):
    """The same open problem under another item of at least equal severity."""
    others = [
        other
        for other in others
        if SEVERITIES.index(other["severity"]) >= SEVERITIES.index(item["severity"])
    ]
    ids = advisory_ids(item.get("advisory"), item["title"])
    same_title = [
        other
        for other in others
        if other["title"].strip().casefold() == item["title"].strip().casefold()
    ]
    if not ids and same_title:
        return same_title[0]
    listed = lookups.advisories(component.id)
    if not listed:
        return None
    if component.ecosystem != "OS":
        return None if ids else _restated(item, others, lookups.flaws(component.id))
    if not comparable(listed):
        return None
    current = advisory_ids(*listed)
    if not ids:
        # "Flagged by distro advisories": redundant once others name them all.
        named = [o for o in others if advisory_ids(o.get("advisory"), o["title"])]
        covered = set().union(
            *(advisory_ids(o.get("advisory"), o["title"]) for o in named)
        ) if named else set()
        return named[0] if current <= covered else None
    remaining = ids & current
    if not remaining or not from_distro(item, ids):
        return None
    for other in others:
        if remaining <= advisory_ids(other.get("advisory"), other["title"]):
            return other
    return None


def _about_the_list(item) -> bool:
    """Whether the title means the distribution's list, not particular flaws."""
    title = item["title"]
    if not CATCH_ALL.search(title) or NOTICE.search(item.get("advisory") or ""):
        return False
    if VAGUE.search(title):
        return True
    named = f"{item.get('advisory') or ''} {title}"
    return not (advisory_ids(named) or NOTICE.search(named))


def _catch_all(item, component, entry, others):
    """An entry for "whatever the distribution lists", with nothing left to hold.

    Flaws with no fix that are neither exploited nor rated high are counted by
    code now. Any other listed flaw keeps the entry until a narrower item
    names it, so none drops off the list.
    """
    if (
        component.ecosystem != "OS"
        or _is_kernel(component)
        or entry.get("receipt_status") not in CHECKED
        or not _about_the_list(item)
        # A confirmed or high-rated claim is more than a reminder.
        or item["status"] == "confirmed"
        or item["severity"] not in {"info", "low", "medium"}
    ):
        return None
    covered = set().union(
        *(
            advisory_ids(other.get("advisory"), other["title"])
            for other in others
            if not _about_the_list(other)
        )
    )
    rows = entry.get("advisories") or []
    for row in rows:
        if not row.get("quiet") and not advisory_ids(row["id"], row.get("flaw")) & covered:
            return None
    # A flaw the entry mentions that no lookup lists yet, such as one announced
    # today, would otherwise be neither listed nor counted.
    listed = advisory_ids(*(r["id"] for r in rows), *(r.get("flaw") for r in rows))
    if mentioned_ids(item) - listed - covered:
        return None
    return (
        "Catch-all entry. What the distribution still lists for it has no fix, is "
        "not on the exploited list and is not rated high by the distribution, or "
        "has its own item; "
        "such flaws are counted by the script. A fix or a higher rating makes "
        "them reportable again."
    )


def prune(stored, inventory, facts, aliases, complete, checked_at, records=None):
    """Return (items still open, items closed with their resolution)."""
    lookups = _Lookups(inventory, facts)
    closed = {}
    for key, item in stored.items():
        component = inventory.get_component(item["component_id"])
        reason = (
            _uninstalled(item, inventory, aliases, complete)
            if component is None
            else _unlisted(
                item,
                component,
                lookups,
                facts["components"].get(component.id) or {},
                records or {},
            )
            or _fixed_by_records(
                item,
                component,
                facts["components"].get(component.id) or {},
                records or {},
                lookups.advisories(component.id),
            )
        )
        if reason:
            closed[key] = reason
    # Newest first, so the earliest matching item is the one that stays.
    for key, item in sorted(
        stored.items(), key=lambda pair: (pair[1]["first_seen"], pair[0]), reverse=True
    ):
        component = inventory.get_component(item["component_id"])
        if key in closed or component is None:
            continue
        others = [
            other
            for other_key, other in stored.items()
            if other_key != key
            and other_key not in closed
            and other["component_id"] == item["component_id"]
        ]
        keeper = _superseded(item, others, component, lookups)
        if keeper is not None:
            closed[key] = f"Duplicate; still tracked as: {keeper['title'][:200]}"
    for key, item in stored.items():
        component = inventory.get_component(item["component_id"])
        if key in closed or component is None:
            continue
        others = [
            other
            for other_key, other in stored.items()
            if other_key != key
            and other_key not in closed
            and other["component_id"] == item["component_id"]
        ]
        entry = facts["components"].get(component.id) or {}
        reason = _catch_all(item, component, entry, others)
        if reason:
            closed[key] = reason
    return (
        {key: item for key, item in stored.items() if key not in closed},
        [
            {**stored[key], "resolution": reason, "resolved_at": checked_at}
            for key, reason in closed.items()
        ],
    )
