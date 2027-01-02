"""Deterministic closing of standing items before the daily review."""

import json
from pathlib import Path

import pytest

from security_watch import orchestrate
from security_watch.models import Inventory
from security_watch.prune import _at_least, closure_ids, prune

from .helpers import report_payload
from .test_orchestrate import CLEAN_INVENTORY, _standing_item, run_once

OSV = "https://osv.dev/vulnerability/"


def setup(*components, **receipts):
    """components: (id, name, version, ecosystem); receipts: id -> ids or None."""
    receipts = {key.replace("__", "-"): value for key, value in receipts.items()}
    inventory = Inventory.model_validate(
        {
            "schema_version": 1,
            "environment": "test",
            "components": [
                {
                    "id": cid, "name": name, "version": version, "ecosystem": ecosystem,
                    "notes": "host package" if ecosystem == "OS" else None,
                }
                for cid, name, version, ecosystem in components
            ],
        }
    )
    facts = {"components": {}}
    for cid, *_ in components:
        listed = receipts.get(cid, "unchecked")
        facts["components"][cid] = {
            "receipt_status": listed if isinstance(listed, str)
            else "affected" if listed else "clean",
            "advisories": [
                {"id": row, "url": OSV + row} for row in listed
            ] if not isinstance(listed, str) else [],
        }
    return inventory, facts


def item(cid, title="Known issue", advisory="not stated", sources=("https://a.test/",), **more):
    return dict(
        _standing_item(cid), title=title, advisory=advisory, sources=list(sources), **more
    )


def closed(items, inventory, facts, complete=True):
    stored = {str(number): value for number, value in enumerate(items)}
    kept, gone = prune(stored, inventory, facts, ["main", "pi"], complete, "now")
    assert len(kept) + len(gone) == len(items)
    assert all(row["resolution"] and row["resolved_at"] == "now" for row in gone)
    return sorted(set(map(int, stored)) - set(map(int, kept)))


SUDO = ("main-sudo", "sudo", "1.9-3+deb13u9", "OS")


@pytest.mark.parametrize("complete, expected", [(True, [0, 2]), (False, [])])
def test_uninstalled_host_packages(complete, expected):
    items = [
        item("main-linux-image-7.1.5-generic", advisory="CVE-2026-1000"),
        item("main-other", advisory="CVE-2026-1000"),  # Kind unknown: keep.
        item("main-curl", advisory="CVE-2026-1000", ecosystem="OS"),
        item("web", advisory="CVE-2026-1000", ecosystem="container"),  # May be stopped.
        item("pi-linux-image-6.12.1-v8", advisory="CVE-2026-1000"),  # Host not read.
    ]
    assert closed(items, *setup(SUDO), complete) == expected


@pytest.mark.parametrize(
    "listed, advisory, sources, expected",
    [
        (["DEBIAN-CVE-2026-2000"], "DEBIAN-CVE-2026-1000", ["https://a.test/"], [0]),
        ([], "CVE-2026-1000", [OSV + "DEBIAN-CVE-2026-1000"], [0]),
        # A "many advisories" item is not settled by the one record it links.
        ([], "not stated", [OSV + "DEBIAN-CVE-2026-1000"], []),
        ([], "CVE-2026-1000 (+ 22 Dec kernel batch)", [OSV + "DEBIAN-CVE-2026-1000"], []),
        (["DEBIAN-CVE-2026-1000"], "DEBIAN-CVE-2026-1000", ["https://a.test/"], []),
        # Partly fixed, never a distro record, unclear notice, no usable lookup.
        (["DEBIAN-CVE-2026-1000"], "DEBIAN-CVE-2026-1000 / DEBIAN-CVE-2026-3000", ["x"], []),
        ([], "CVE-2026-1000", ["https://news.test/CVE-2026-1000"], []),
        (["USN-1234-1"], "UBUNTU-CVE-2026-1000", ["https://a.test/"], []),
        ("error", "DEBIAN-CVE-2026-1000", ["https://a.test/"], []),
        ("unchecked", "DEBIAN-CVE-2026-1000", ["https://a.test/"], []),
    ],
)
def test_distro_records(listed, advisory, sources, expected):
    items = [item("main-sudo", advisory=advisory, sources=sources)]
    assert closed(items, *setup(SUDO, main__sudo=listed)) == expected


GHSA = "GHSA-82w8-qh3p-5jfq"
APP = [
    ("tool-starlette", "starlette", "1.10.0", "PyPI"),
    ("tool-fastapi", "fastapi", "0.168.3", "PyPI"),
    ("old-starlette", "starlette", "0.52.1", "PyPI"),
]


def test_misread_python_version_closes_only_with_proof_of_coverage():
    items = [
        item(cid, advisory="CVE-2026-54283", sources=["https://github.com/advisories/" + GHSA])
        for cid in ("tool-starlette", "tool-fastapi", "old-starlette")
    ]
    known = dict(tool__starlette=[], tool__fastapi=[], old__starlette=[GHSA])
    assert closed(items, *setup(*APP, **known)) == [0, 1]
    # Nobody lists it: the database may simply not know the advisory.
    assert closed(items, *setup(*APP, **dict(known, old__starlette=[]))) == []
    assert closed(items, *setup(*APP, **dict(known, tool__starlette=[GHSA]))) == []
    assert closed(items, *setup(*APP, **dict(known, tool__starlette="error"))) == []


@pytest.mark.parametrize(
    "package_version, listed, change, expected",
    [
        ("1.115.0", [], {}, [0, 1]),
        ("1.115.0", [GHSA], {}, []),
        ("1.115.0", "error", {}, []),
        ("1.115.0", [], {"status": "confirmed"}, []),
        ("1.115.0", [], {"advisory": "CVE-2026-1000"}, []),
        ("1.115.0", [], {"sources": ["https://github.com/advisories/" + GHSA]}, []),
        ("1.114.0", [], {}, [1]),  # The container runs something else.
    ],
)
def test_unnamed_claim_against_clean_lookup(package_version, listed, change, expected):
    items = [
        item(cid, **{"status": "possible", **change}) for cid in ("litellm", "litellm-litellm")
    ]
    inventory, facts = setup(
        ("litellm", "litellm", "1.115.0", "container"),
        ("litellm-litellm", "litellm", package_version, "PyPI"),
        litellm__litellm=listed,
    )
    assert closed(items, inventory, facts) == expected


def test_failed_sibling_lookup_keeps_the_item_open():
    parts = [(f"{o}-{n}", n, "1", "PyPI") for o in ("tool", "old") for n in ("a", "b")]
    items = [item("tool-a", advisory="CVE-2026-1", sources=["https://x.test/" + GHSA])]
    known = dict(tool__a=[], tool__b=[], old__a=[GHSA], old__b=[GHSA])
    assert closed(items, *setup(*parts, **known)) == [0]
    assert closed(items, *setup(*parts, **dict(known, tool__b="error"))) == []


def test_duplicates_keep_the_item_that_names_the_advisories():
    systemd = ("main-systemd", "systemd", "255", "OS")
    record = "UBUNTU-CVE-2026-40228"
    items = [
        item("main-systemd", "flagged by two advisories"),
        item("main-systemd", "still flagged", record),
        item("main-systemd", "one cleared", record + " (UBUNTU-CVE-2026-121876 cleared)",
             first_seen="2026-12-26T00:00:00+00:00"),
        item("main-systemd", "news item", "CVE-2026-9999"),
    ]
    assert closed(items, *setup(systemd, main__systemd=[record])) == [0, 2]
    # A listed advisory that no named item covers keeps the general one open.
    more = [record, "UBUNTU-CVE-2026-5000"]
    assert closed(items, *setup(systemd, main__systemd=more)) == [2]
    alone = [items[0], item("main-systemd", "Flagged again")]
    assert closed(alone, *setup(systemd, main__systemd=[record])) == []


def test_same_title_merges_into_the_named_item():
    lib = ("mcpo-cryptography", "cryptography", "46.0.5", "PyPI")
    items = [
        item("mcpo-cryptography", "Same", status="confirmed"),
        item("mcpo-cryptography", "same", "CVE-2026-1000"),
        item("mcpo-cryptography", "Other", status="confirmed"),
    ]
    assert closed(items, *setup(lib, mcpo__cryptography=[GHSA])) == [0]
    items[1]["severity"] = "low"  # Never fold into a milder item.
    assert closed(items, *setup(lib, mcpo__cryptography=[GHSA])) == []
    twins = [item("mcpo-cryptography", "Same", status="confirmed") for _ in range(2)]
    assert len(closed(twins, *setup(lib, mcpo__cryptography=[GHSA]))) == 1


def test_run_reports_and_commits_pruned_items(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    gone = item("main-linux-image-1.0.0-generic", "Old kernel", "CVE-2026-1000")
    (state_dir / "standing.json").write_text(json.dumps({"x": gone}))
    inventory = json.loads(json.dumps(CLEAN_INVENTORY))
    inventory["host"].update(
        alias="main", packages=[{"name": "sudo", "version": "1.9", "source": "sudo"}]
    )
    clear = orchestrate.SecurityReport.model_validate(
        report_payload(
            assessment="no_actionable_findings", findings=[],
            checked_component_ids=["web-app"],
        )
    )
    _, _, state = run_once(tmp_path, value=clear, inventory=inventory)
    assert len(json.loads((state_dir / "standing.json").read_text())) == 1  # Manual run.
    _, _, state = run_once(tmp_path, notify=True, value=clear, inventory=inventory)
    assert "1 resolved" in state["notify"][0]["body"]
    archive = json.loads((state_dir / "latest.json").read_text())
    assert "no longer installed" in archive["resolved_findings"][0]["resolution"]
    assert json.loads((state_dir / "standing.json").read_text()) == {}


KERNEL = [["2.6.15", "6.12.119"], ["6.13.0", "6.18.65"], ["6.19.0", "7.3.6"]]


@pytest.mark.parametrize(
    "version, ranges, expected",
    [
        ("1:6.18.65-1+rpt1", KERNEL, [0]),
        ("7.3.9-76070309-generic", KERNEL, [0]),
        ("1:6.18.64-1+rpt1", KERNEL, []),
        ("7.3.5-1", KERNEL, []),
        ("26.11.10", KERNEL, []),  # A board vendor's own numbering.
        ("26.11.10-1", KERNEL, []),
        ("6.18.65-1", [["6.13.0", ""]], []),  # No fix for the branch yet.
        ("6.18.65-1", [], []),
    ],
)
def test_kernel_items_close_once_past_every_fix(version, ranges, expected):
    inventory, facts = setup(("pi-linux-image-rpi", "linux-image-rpi", version, "OS"))
    stored = {"0": item("pi-linux-image-rpi", advisory="CVE-2026-1000")}
    records = {"CVE-2026-1000": {"releases": {}, "kernel": ranges}}
    assert closure_ids(stored, inventory, facts) == ["CVE-2026-1000"]
    _, gone = prune(stored, inventory, facts, ["pi"], True, "now", records)
    assert [0] * len(gone) == expected


@pytest.mark.parametrize(
    "advisory, fixed, expected",
    [
        ("CVE-2026-1000 / CVE-2026-1001", ["1.9-3+deb13u8", "1.9-3+deb13u9"], 1),
        ("CVE-2026-1000 / CVE-2026-1001", ["1.9-3+deb13u8", "1.9-3+deb13u10"], 0),
        ("CVE-2026-1000 / CVE-2026-1001", ["1.9-3+deb13u8", ""], 0),
        ("CVE-2026-1000 / CVE-2026-1001", ["1.9-3+deb13u8"], 0),  # One unread.
        ("CVE-2026-1000 / USN-9466-1", ["1.9-3+deb13u8"], 0),
    ],
)
def test_package_items_close_only_when_every_record_has_the_fix(advisory, fixed, expected):
    inventory, facts = setup(SUDO, main__sudo=[])
    facts["components"]["main-sudo"].update(package="sudo", release="Debian:13")
    stored = {"0": item("main-sudo", advisory=advisory)}
    records = {
        f"DEBIAN-CVE-2026-{1000 + number}": {"releases": {"Debian:13|sudo": {"fixed": value}}}
        for number, value in enumerate(fixed)
    }
    _, gone = prune(stored, inventory, facts, ["main"], True, "now", records)
    assert len(gone) == expected


@pytest.mark.parametrize(
    "change, listed, expected",
    [
        ({}, None, 1),
        ({"advisory": "CVE-2026-1000 (+ 22 Dec kernel batch)"}, None, 0),
        ({"title": "Kernel batch fixes"}, None, 0),
        # Another flaw named only in the text has to be fixed too.
        ({"impact": "Also CVE-2026-2000."}, None, 0),
        ({}, ["DEBIAN-CVE-2026-1000"], 0),  # The lookup still lists it.
    ],
)
def test_records_close_only_what_the_item_fully_names(change, listed, expected):
    inventory, facts = setup(("pi-linux-image-rpi", "linux-image-rpi", "6.18.71-1", "OS"))
    if listed is not None:
        facts["components"]["pi-linux-image-rpi"] = {
            "receipt_status": "affected",
            "advisories": [{"id": row, "url": OSV + row} for row in listed],
        }
    value = item("pi-linux-image-rpi", advisory="CVE-2026-1000")
    value.update(change)
    records = {
        "CVE-2026-1000": {"releases": {}, "kernel": KERNEL},
        "CVE-2026-2000": {"releases": {}, "kernel": [["6.13.0", ""]]},
    }
    _, gone = prune({"0": value}, inventory, facts, ["pi"], True, "now", records)
    assert len(gone) == expected


@pytest.mark.parametrize("listed, expected", [([], 1), (["DEBIAN-CVE-2021-3156"], 0)])
def test_background_mentions_must_not_be_listed(listed, expected):
    inventory, facts = setup(SUDO, main__sudo=listed)
    facts["components"]["main-sudo"].update(package="sudo", release="Debian:13")
    value = item("main-sudo", advisory="CVE-2026-1000")
    value["impact"] = "The old CVE-2021-3156 is long patched."
    records = {
        "DEBIAN-CVE-2026-1000": {"releases": {"Debian:13|sudo": {"fixed": "1.9-3+deb13u9"}}},
        "DEBIAN-CVE-2021-3156": {"releases": {}},  # Says nothing about this release.
    }
    _, gone = prune({"0": value}, inventory, facts, ["main"], True, "now", records)
    assert len(gone) == expected


@pytest.mark.parametrize(
    "record, expected",
    [
        (None, 0),  # Announced today: no record, and no lookup lists it yet.
        ({"releases": {"Debian:13|sudo": {"fixed": ""}}}, 0),
        ({"releases": {"Debian:13|sudo": {"fixed": "1.9-3+deb13u10"}}}, 0),
        ({"releases": {"Debian:13|sudo": {"fixed": "1.9-3+deb13u9"}}}, 1),
    ],
)
def test_a_mentioned_flaw_needs_a_record_on_both_closing_paths(record, expected):
    inventory, facts = setup(SUDO, main__sudo=[])
    facts["components"]["main-sudo"].update(package="sudo", release="Debian:13")
    # One closes on the lookup (it cites a distro record), one on records.
    for sources in ([OSV + "DEBIAN-CVE-2026-1000"], ["https://a.test/"]):
        value = item("main-sudo", advisory="CVE-2026-1000", sources=sources)
        value["impact"] = "Also CVE-2026-2000."
        records = {"DEBIAN-CVE-2026-1000": {"releases": {"Debian:13|sudo": {"fixed": "1.9"}}}}
        if record is not None:
            records["DEBIAN-CVE-2026-2000"] = record
        _, gone = prune({"0": value}, inventory, facts, ["main"], True, "now", records)
        assert len(gone) == expected


@pytest.mark.parametrize(
    "title",
    [
        "flagged affected by large set of Debian advisories",
        "CVE-2026-1000 and +30 more",
        "CVE-2026-1000 plus dozens of further records",
    ],
)
def test_titles_that_cover_more_than_they_name_stay_open(title):
    value = item("main-sudo", title, "CVE-2026-1000", [OSV + "DEBIAN-CVE-2026-1000"])
    assert closed([value], *setup(SUDO, main__sudo=[])) == []


@pytest.mark.parametrize(
    "change, rows, expected",
    [
        ({}, [{"quiet": True}], [0]),
        ({}, [], [0]),
        ({}, [{"quiet": True}, {}], []),  # Fixable, exploited, serious or unread.
        ({"status": "confirmed"}, [{"quiet": True}], []),
        ({"severity": "high"}, [{"quiet": True}], []),
        ({"title": "sudo flaw"}, [{"quiet": True}], []),
    ],
)
def test_catch_all_entries_close_when_nothing_would_be_lost(change, rows, expected):
    inventory, facts = setup(SUDO)
    facts["components"]["main-sudo"] = {
        "receipt_status": "affected" if rows else "clean",
        "advisories": [
            {"id": f"DEBIAN-CVE-2026-{3000 + n}", "url": OSV, **row}
            for n, row in enumerate(rows)
        ],
    }
    value = item("main-sudo", "flagged by many Debian advisories", status="possible",
                 severity="low")
    value.update(change)
    assert closed([value], inventory, facts) == expected


def test_a_catch_all_entry_keeps_a_flaw_no_lookup_lists_yet():
    value = item("main-sudo", "sudo advisory: CVE-2030-9999, no fix yet",
                 status="possible", severity="medium")
    assert closed([value], *setup(SUDO, main__sudo=[])) == []


def test_a_catch_all_entry_waits_for_an_item_naming_its_exploited_flaw():
    inventory, facts = setup(SUDO, main__sudo=["DEBIAN-CVE-2026-3000"])
    entry = item("main-sudo", "flagged by Debian advisory list", "CVE-2026-3000",
                 status="unverified", severity="low")
    assert closed([entry], inventory, facts) == []  # Naming it itself is not enough.
    narrow = item("main-sudo", "sudo CVE-2026-3000 is exploited", "CVE-2026-3000",
                  status="possible", severity="low")
    assert closed([entry, narrow], inventory, facts) == [0]


OLD = ("cryptography 1.0 vulnerable to multiple advisories", "not stated")
NEW = "GHSA-aaaa-aaaa-aaaa / GHSA-bbbb-bbbb-bbbb"


@pytest.mark.parametrize(
    "change, listed, expected",
    [
        ({}, ["GHSA-aaaa-aaaa-aaaa", "GHSA-bbbb-bbbb-bbbb"], [0]),
        # An alias record of a named flaw counts as that flaw.
        ({"impact": "PYSEC-2026-1"}, ["GHSA-aaaa-aaaa-aaaa", "PYSEC-2026-1"], [0]),
        # A listed flaw nobody names, a mentioned one, a higher rating.
        ({}, ["GHSA-aaaa-aaaa-aaaa", "GHSA-cccc-cccc-cccc"], []),
        ({"impact": "also CVE-2026-7000"}, ["GHSA-aaaa-aaaa-aaaa"], []),
        ({"severity": "critical"}, ["GHSA-aaaa-aaaa-aaaa"], []),
        # It names no flaw anywhere, or nothing says what is listed today.
        ({"sources": ["https://a.test/"]}, ["GHSA-aaaa-aaaa-aaaa"], []),
        # Anything but advisory records may be about something else.
        ({"sources": [OSV + "GHSA-aaaa-aaaa-aaaa", "https://a.test/tampered-wheel"]},
         ["GHSA-aaaa-aaaa-aaaa"], []),
        ({}, "unchecked", []),
    ],
)
def test_a_package_entry_restated_by_newer_items(change, listed, expected):
    inventory, facts = setup(("web-lib", "lib", "1.0", "PyPI"), web__lib=listed)
    for row in facts["components"]["web-lib"]["advisories"]:
        if row["id"] == "PYSEC-2026-1":
            row["flaw"] = "GHSA-BBBB-BBBB-BBBB"
    old = item("web-lib", *OLD, sources=[OSV + "GHSA-aaaa-aaaa-aaaa"])
    old.update(change)
    new = item("web-lib", "lib remains below two fixes", NEW)
    assert closed([old, new], inventory, facts) == expected


def test_a_confirmed_entry_is_not_replaced_by_a_possible_one():
    inventory, facts = setup(("web-lib", "lib", "1.0", "PyPI"),
                             web__lib=["GHSA-aaaa-aaaa-aaaa"])
    old = item("web-lib", *OLD, sources=[OSV + "GHSA-aaaa-aaaa-aaaa"])
    new = item("web-lib", "lib remains below two fixes", NEW, status="possible")
    assert closed([old, new], inventory, facts) == []
    old.update(status="possible")
    assert closed([old, new], inventory, facts) == [0]


@pytest.mark.parametrize(
    "title, advisory, expected",
    [
        # About the distribution's list.
        ("sudo flagged by Debian advisories", "not stated", [0]),
        ("sudo in CVE-2026-3000 advisory set", "not stated", [0]),
        ("sudo glibc advisory family remains", "CVE-2026-3000", [0]),
        # About particular flaws, which may be unrated or not listed yet.
        ("sudo advisory CVE-2026-3000: use-after-free", "not stated", []),
        ("sudo use-after-free advisory", "DEBIAN-CVE-2026-3000", []),
        ("Debian security advisory DSA-6301-1 for sudo", "not stated", []),
        ("sudo advisory: multiple vulnerabilities", "DSA-6301-1", []),
        ("Ubuntu advisories for sudo", "USN-9001-1 and USN-9002-1", []),
        # A notice only mentioned in the title, as already applied.
        ("sudo: USN-9730-1 applied, newer advisories open", "not stated", [0]),
    ],
)
def test_only_entries_about_the_list_are_catch_alls(title, advisory, expected):
    inventory, facts = setup(SUDO, main__sudo=["DEBIAN-CVE-2026-3000"])
    for row in facts["components"]["main-sudo"]["advisories"]:
        row["quiet"] = True
    entry = item("main-sudo", title, advisory, status="possible", severity="low")
    assert closed([entry], inventory, facts) == expected


def test_a_raspberry_pi_rebuild_does_not_outrank_a_later_debian_fix():
    assert not _at_least("2.41-12+rpt2+deb13u6", "2.41-12+deb13u7")
    assert _at_least("2.41-12+rpt2+deb13u6", "2.41-12+deb13u6")
    assert _at_least("3.5.10-1~deb13u1+rpt1", "3.5.10-1~deb13u1")
    assert not _at_least("2.41-12+rpt1.1+deb13u6", "2.41-12+deb13u7")
