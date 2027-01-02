from security_watch.followup import fix_keys, merge_findings, package_updates


def row(identifier: str, fix: str = "available", **extra) -> dict:
    return {"id": identifier, "fix": fix, "fixed_version": "3.1", **extra}


def facts(**components) -> dict:
    return {"components": components}


def entry(*rows, status: str = "affected") -> dict:
    return {
        "receipt_status": status,
        "advisories": list(rows),
        "package": "openssl",
        "release": "Debian:13",
        "version": "3.0",
    }


def test_one_update_per_package_release_and_only_when_a_fix_exists() -> None:
    value = facts(
        a=entry(row("CVE-2026-10000", priority="high"), row("CVE-2026-10001", "none")),
        b=entry(row("CVE-2026-10000")),
    )
    [update] = package_updates(value, frozenset({"b"}))
    assert update["instances"] == ["a", "b"]
    assert (update["flaws"], update["serious"], update["update_waiting"]) == (1, 1, True)


def test_failed_lookup_keeps_known_fixes() -> None:
    value = facts(a=entry(status="error"), b=entry(row("CVE-2026-10000")))
    # "c" was not read at all, such as a host that could not be reached.
    assert fix_keys(value, {"a|CVE-2026-9", "c|CVE-2026-8"}) == {
        "c|CVE-2026-8",
        "a|CVE-2026-9",
        "b|CVE-2026-10000",
    }


def test_merge_needs_the_same_flaws_and_fix() -> None:
    def finding(component: str, fixed: str, advisory: str = "CVE-2026-10000") -> dict:
        return {
            "component": component,
            "advisory": advisory,
            "title": f"Flaw on {component}",
            "reason": "Impact.",
            "action": "Update.",
            "installed_version": f"6.18.65 on {component}",
            "affected_versions": "not stated",
            "fixed_version": fixed,
            "priority": "update_soon",
            "status": "confirmed",
            "exploited": "no",
            "sources": [f"https://example.com/{component}"],
        }

    merged = merge_findings(
        [
            finding("pi-a", "6.18.71 or later"),
            finding("pi-b", "6.18.71; then purge"),
            finding("main", "7.3.11"),
            finding("x", "not stated", "not stated"),
            finding("y", "not stated", "not stated"),
        ]
    )
    assert [item["component"] for item in merged] == ["pi-a, pi-b", "main", "x", "y"]
    assert len(merged[0]["sources"]) == 2
    # Nothing written about one instance may stand for all of them.
    assert merged[0]["title"] == "CVE-2026-10000 on 2 components"
    assert merged[0]["reason"].startswith("Reported as: Flaw on pi-a | Flaw on pi-b.")
    assert merged[0]["installed_version"] == (
        "pi-a: 6.18.65 on pi-a; pi-b: 6.18.65 on pi-b"
    )
    assert merged[0]["action"] == "Update."
    assert merged[1]["title"] == "Flaw on main"


def test_a_flaw_listed_by_two_databases_counts_once() -> None:
    fix = {"fix": "available", "fixed_version": "1.3.1", "flaw": "CVE-2026-10000"}
    value = facts(
        a=entry(row("GHSA-aaaa-bbbb-cccc", **fix), row("PYSEC-2026-1", **fix))
    )
    assert package_updates(value, frozenset())[0]["flaws"] == 1
    assert fix_keys(value, set()) == {"a|CVE-2026-10000"}


def test_a_read_component_forgets_a_flaw_it_no_longer_lists() -> None:
    value = facts(a=entry(status="clean"), b=entry({"id": "GHSA-x", "url": "u"}))
    assert fix_keys(value, {"a|CVE-2026-9", "b|CVE-2026-8"}) == {"b|CVE-2026-8"}
