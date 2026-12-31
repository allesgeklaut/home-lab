import json

from security_watch.modelview import ROW_BUDGET, ROWS_PER_INSTANCE, model_facts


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


def shown_ids(view: dict, cid: str) -> list[str]:
    return [row.split()[1] for row in view["components"][cid]["advisories"]]


def test_size_stays_capped_however_many_advisories_arrive() -> None:
    many = [advisory(100000 + n, summary="x" * 400) for n in range(5000)]
    components = {f"host{n}-package": entry(many) for n in range(20)}
    view = model_facts(facts(components), [])
    rows = [row for c in view["components"].values() for row in c["advisories"]]
    assert sum(map(len, rows)) <= ROW_BUDGET
    assert len(json.dumps(view, indent=2)) < ROW_BUDGET * 2
    for component in view["components"].values():
        assert 1 <= len(component["advisories"]) <= ROWS_PER_INSTANCE
        assert component["more"] == 5000 - len(component["advisories"])


def test_cited_and_exploited_advisories_stay_in_view() -> None:
    old = [advisory(n) for n in range(10000, 10100)]
    view = model_facts(
        facts({"pi-ssh": entry(old, kev=[{"cve": "CVE-2026-10001"}])}),
        [{"component_id": "pi-ssh", "advisory": "CVE-2026-10000", "title": "Old flaw"}],
    )
    ids = shown_ids(view, "pi-ssh")
    assert ids[:2] == ["DEBIAN-CVE-2026-10001", "DEBIAN-CVE-2026-10000"]
    assert ids[2] == "DEBIAN-CVE-2026-10099"  # then the newest


def test_components_with_nothing_to_show_are_only_listed() -> None:
    view = model_facts(facts({"quiet": entry(), "new-one": entry(new=True)}), [])
    assert view["nothing_to_show"] == {"clean": ["quiet"]}
    assert view["components"] == {"new-one": {"status": "clean", "flags": ["new"]}}
