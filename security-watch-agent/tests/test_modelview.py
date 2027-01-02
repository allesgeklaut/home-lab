import json

from security_watch.modelview import ROW_BUDGET, ROWS_PER_LIST, model_facts


def advisory(number: int, **extra) -> dict:
    return {
        "ref": f"R{number:010d}",
        "id": f"DEBIAN-CVE-2026-{number}",
        "url": f"https://osv.dev/vulnerability/DEBIAN-CVE-2026-{number}",
        "summary": "",
        "affected_versions": "not stated",
        "fixed_version": "not stated",
        **extra,
    }


def entry(advisories=(), **extra) -> dict:
    return {
        "advisories": list(advisories),
        "receipt_status": "affected" if advisories else "clean",
        "receipt_error": "",
        "kev": [],
        "new": False,
        "changed": False,
        "due": False,
        "image": None,
        "upstream": None,
        **extra,
    }


def facts(components: dict) -> dict:
    return {"components": components, "attention": list(components)}


def shown_ids(view: dict, key: str) -> list[str]:
    return [row.split()[1] for row in view["packages"][key]["advisories"]]


def test_size_stays_capped_however_many_advisories_arrive() -> None:
    many = [advisory(100000 + n, summary="x" * 400) for n in range(5000)]
    components = {f"host{n}-package": entry(many) for n in range(20)}
    view = model_facts(facts(components), [])
    rows = [row for c in view["packages"].values() for row in c["advisories"]]
    assert sum(map(len, rows)) <= ROW_BUDGET
    assert len(json.dumps(view, indent=2)) < ROW_BUDGET * 2
    for shared in view["packages"].values():
        assert 1 <= len(shared["advisories"]) <= ROWS_PER_LIST
        assert shared["more"] == 5000 - len(shared["advisories"])


def test_cited_and_exploited_advisories_stay_in_view() -> None:
    old = [advisory(n) for n in range(10000, 10100)]
    view = model_facts(
        facts({"pi-ssh": entry(old, kev=[{"cve": "CVE-2026-10001"}])}),
        [{"component_id": "pi-ssh", "advisory": "CVE-2026-10000", "title": "Old flaw"}],
    )
    ids = shown_ids(view, "pi-ssh")
    assert ids[:2] == ["DEBIAN-CVE-2026-10001", "DEBIAN-CVE-2026-10000"]
    assert ids[2] == "DEBIAN-CVE-2026-10099"  # then the newest


def test_a_malware_record_is_never_cut() -> None:
    rows = [advisory(10000 + n, fix="available") for n in range(40)]
    rows.append(dict(advisory(1, fix="none"), id="MAL-2026-1"))
    view = model_facts(facts({"web-lib": entry(rows)}), [])
    assert shown_ids(view, "web-lib")[0] == "MAL-2026-1"

    # Nor does it push a cited row out when the budget only holds those.
    long = [advisory(n, summary="x" * 400) for n in range(10000, 10012)]
    long.append(dict(advisory(1), id="MAL-2026-1"))
    cited = [{"component_id": "web-lib", "title": "t",
              "advisory": " ".join(f"CVE-2026-{n}" for n in range(10000, 10012))}]
    view = model_facts(facts({"web-lib": entry(long)}), cited)
    assert len(shown_ids(view, "web-lib")) == 13


def test_components_with_nothing_to_show_are_only_listed() -> None:
    view = model_facts(facts({"quiet": entry(), "new-one": entry(new=True)}), [])
    assert view["nothing_to_show"] == {"clean": ["quiet"]}
    assert view["components"] == {"new-one": {"status": "clean", "flags": ["new"]}}


def test_instances_of_one_package_share_a_list() -> None:
    rows = [advisory(10000, fix="none", quiet=True), advisory(10001, fix="available")]
    where = {"package": "openssh", "release": "Debian:13", "version": "1:10"}
    view = model_facts(
        facts({"pi-ssh": entry(rows, **where), "odroid-ssh": entry(rows, **where)}), []
    )
    key = "openssh 1:10 (Debian:13)"
    assert view["packages"][key]["instances"] == ["pi-ssh", "odroid-ssh"]
    assert shown_ids(view, key) == ["DEBIAN-CVE-2026-10001"]
    assert view["packages"][key]["no_fix_yet"] == 1
    assert view["components"]["odroid-ssh"]["package"] == key
