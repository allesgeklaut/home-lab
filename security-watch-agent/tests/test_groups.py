from security_watch.groups import for_release, is_quiet, notable, release_key

ROW = {"id": "DEBIAN-CVE-2026-10000", "fixed_version": "9", "affected_versions": "< 9"}


def detail(fixed: str = "", priority: str = "unimportant") -> dict:
    return {"releases": {"Debian:13|openssh": {"fixed": fixed, "priority": priority}}}


def test_release_key_matches_the_collector_spelling() -> None:
    assert release_key("PyPI", "Foo_Bar.baz") == "PyPI|foo-bar-baz"
    assert release_key("Debian:13", "openssh") == "Debian:13|openssh"


def test_fix_comes_from_the_installed_release() -> None:
    open_row = for_release(ROW, detail(), "Debian:13", "openssh")
    assert (open_row["fix"], open_row["fixed_version"]) == ("none", "not stated")
    fixed = for_release(ROW, detail("10.0-2"), "Debian:13", "openssh")
    assert (fixed["fix"], fixed["affected_versions"]) == ("available", "< 10.0-2")
    # A release the record does not list stays undecided.
    assert for_release(ROW, detail(), "Debian:12", "openssh")["fix"] == "unknown"
    # Without release data the row is left as it was.
    assert for_release(ROW, {}, "Debian:13", "openssh") is ROW


def test_only_unfixed_ordinary_flaws_are_quiet() -> None:
    def row(**changes) -> dict:
        return for_release(ROW, detail(**changes), "Debian:13", "openssh")

    assert is_quiet(row(), set())
    assert not is_quiet(row(), {"CVE-2026-10000"})
    assert not is_quiet(row(priority="high"), set())
    assert not is_quiet(row(fixed="10"), set())
    assert not is_quiet(ROW, set())
    assert not notable({"advisories": [dict(ROW, quiet=True)]})
    assert notable({"advisories": [dict(ROW, quiet=True), ROW]})
