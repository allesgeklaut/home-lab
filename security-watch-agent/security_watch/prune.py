"""Close standing items that today's inventory and lookups already settle.

Every rule here is deterministic: it reads the collected inventory and the
advisory receipts, never model text beyond the identifiers an item cites. An
item no rule covers stays open for the review session.
"""

from __future__ import annotations

import re

from .identity import advisory_ids

DISTRO_RECORD = re.compile(r"\b(?:UBUNTU|DEBIAN)-CVE-\d{4}-\d{4,}\b", re.IGNORECASE)
CHECKED = {"affected", "clean"}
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
        for component in inventory.components:
            entry = facts["components"].get(component.id) or {}
            if entry.get("receipt_status") in CHECKED:
                self.rows[component.id] = [a["id"] for a in entry["advisories"]]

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


def _unlisted(item, component, lookups):
    listed = lookups.advisories(component.id)
    if listed is None:
        return None
    ids = item_ids(item)
    if component.ecosystem == "OS":
        if (
            from_distro(item, ids)
            and comparable(listed)
            and not ids & advisory_ids(*listed)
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
    if component.ecosystem != "OS" or not listed or not comparable(listed):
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


def prune(stored, inventory, facts, aliases, complete, checked_at):
    """Return (items still open, items closed with their resolution)."""
    lookups = _Lookups(inventory, facts)
    closed = {}
    for key, item in stored.items():
        component = inventory.get_component(item["component_id"])
        reason = (
            _uninstalled(item, inventory, aliases, complete)
            if component is None
            else _unlisted(item, component, lookups)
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
    return (
        {key: item for key, item in stored.items() if key not in closed},
        [
            {**stored[key], "resolution": reason, "resolved_at": checked_at}
            for key, reason in closed.items()
        ],
    )
