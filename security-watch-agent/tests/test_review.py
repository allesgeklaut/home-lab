import json
import time

import pytest

from security_watch import orchestrate
from security_watch.identity import clean_title, finding_key
from security_watch.review import Journal, _meets_target, annotate, reference
from security_watch.runner_validate import ReportInputError, _load_research

from .helpers import INVENTORY, URL1, URL2, agent_payload, inventory
from .test_runner_validate import _search


@pytest.fixture
def journal(tmp_path):
    for name, value in {
        "inventory": INVENTORY,
        "standing": [{"component_id": "web-app", "title": "CVE-2025-1234"}],
        "facts": {
            "components": {
                "api-service": {
                    "receipt_status": "affected",
                    "advisories": [{"id": "CVE-2025-9876", "url": URL2}],
                }
            }
        },
    }.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(value))
    return Journal(tmp_path, tmp_path, time.time() + 60)


def finding(ref):
    item = agent_payload()["findings"][0]
    del item["sources"]
    return dict(item, evidence_refs=[ref])


def overview():
    return {
        k: v
        for k, v in agent_payload().items()
        if k in {"assessment", "summary", "limitations", "research_notes"}
    }


def search(journal, tmp_path):
    events = _search("a", "Acme Web App updates", [("CVE-2025-1234", URL1)])
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    return next(iter(journal.call("search_index", events[-1]["data"])))


def test_search_refs_and_disclosures(journal, tmp_path):
    ref = search(journal, tmp_path)
    assert ref == reference("S", URL1)
    result = journal.call("submit_findings", {"findings": [finding(ref)]})
    assert result["unchecked"] == ["web-app"]
    assert "error" in journal.call("finish_review", overview())
    journal.call(
        "record_review",
        {
            "checked_component_ids": ["web-app"],
            "disclosures": {"api-service": "Unresolved"},
        },
    )
    assert journal.call("finish_review", overview())["finished"]

    def validate():
        return orchestrate.validate_run(
            journal.output,
            tmp_path / "inventory.json",
            tmp_path / "events.jsonl",
            facts=json.loads((tmp_path / "facts.json").read_text()),
        )

    assert validate().report.findings[0].evidence_ids == ["E1"]
    (tmp_path / "events.jsonl").write_text("")
    with pytest.raises(orchestrate.OrchestrateError):
        validate()


def test_batch_retry_restart_and_correction(journal, tmp_path):
    ref = next(iter(journal.receipts))
    correct = dict(finding(ref), component_id="api-service", advisory="CVE-2025-9876")
    invalid = dict(correct, advisory="CVE-2025-1234")
    result = journal.call(
        "submit_findings",
        {
            "findings": [
                finding(ref),
                correct,
                invalid,
                finding("Sunknown"),
                dict(correct, impact="x" * 1001),
            ]
        },
    )
    assert ["error" in r for r in result["items"]] == [True, False, True, True, True]
    resumed = Journal(tmp_path, tmp_path, time.time() + 10)
    search(resumed, tmp_path)
    assert resumed.submit(correct) == "F1"
    assert resumed.call("finish_review", overview())["finished"]
    assert resumed.submit(dict(correct, replace_id="F1", impact="Corrected")) == "F1"
    with pytest.raises(ReportInputError, match="overview"):
        _load_research(resumed.output, inventory())
    resumed.call("finish_review", overview())
    report, lines = _load_research(resumed.output, inventory())
    assert lines == [1]
    assert report.findings[0].impact == "Corrected"


def test_grouped_update_names_secondary_advisory_in_impact(journal):
    item = finding(next(iter(journal.receipts)))
    item.update(
        component_id="api-service",
        title="Update covering CVE-2025-1234 and related fixes",
        impact="The release also fixes CVE-2025-9876.",
    )
    assert journal.submit(item) == "F1"
    with pytest.raises(ValueError, match="does not match"):
        journal.submit(dict(item, impact="Only CVE-2025-1234."))


def test_grouped_ghsa_requires_complete_suffix(journal):
    journal.receipts["Rtest"] = ("web-app", "GHSA-aaaa-bbbb-cccc", URL1)
    item = finding("Rtest")
    item.update(title="GHSA-1111-2222-3333", impact="Other GHSA IDs: aaaa-bbbb-cccc")
    assert journal.submit(item) == "F1"
    with pytest.raises(ValueError, match="does not match"):
        journal.submit(dict(item, impact="Other GHSA IDs: aaaa-bbbb-cccc1"))


def test_same_url_different_instances():
    facts = {
        "components": {
            k: {"advisories": [{"id": "A", "url": URL1}]}
            for k in ("web-app", "api-service")
        }
    }
    annotate(facts, [])
    assert len({c["advisories"][0]["ref"] for c in facts["components"].values()}) == 2


def test_only_primary_links_are_eligible(journal):
    text = f"## [primary]({URL1})\nSee [other]({URL2})"
    assert journal.call("search_index", {"content": text}) == {
        reference("S", URL1): "primary"
    }
    assert journal.call("review_status", {"source_filter": "web-app"})["sources"] == {
        reference("S", URL1): URL1
    }
    assert set(
        journal.call("review_status", {"source_filter": "api-service"})["sources"]
    ) == set(journal.receipts)


def test_resolution_needs_explicit_matching_evidence(journal, tmp_path):
    ref = search(journal, tmp_path)
    path = tmp_path / "events.jsonl"
    decision = {
        "standing_id": "W1",
        "disposition": "not_affected",
        "verified_version": "2.4.1",
        "reason": "Verified fix",
    }
    assert "error" in journal.call("record_review", decision)
    assert journal.resolutions(path, inventory()) == {}
    journal.call("record_review", dict(decision, evidence_refs=[ref]))
    key = finding_key("web-app", "CVE-2025-1234")
    assert journal.resolutions(path, inventory()) == {key: "Verified fix"}
    journal.standing["W1"]["title"] = "CVE-2025-9999"
    assert journal.resolutions(path, inventory()) == {}
    journal.standing["W1"]["component_id"] = "api-service"
    assert journal.resolutions(path, inventory()) == {}


def test_standing_recheck_does_not_imply_remediation(journal, tmp_path):
    ref = search(journal, tmp_path)
    journal.standing["W1"]["installed_version"] = "2.4.1"
    decision = {
        "standing_id": "W1", "reason": "Rechecked", "evidence_refs": [ref],
        "verified_version": "2.4.1",
    }
    for outcome in ("resolved", "fixed"):
        assert "error" in journal.call("record_review", dict(decision, disposition=outcome))
    journal.record(dict(decision, disposition="still_affected"))
    assert journal.missing_standing() == ["W1"]
    assert "W1" in journal.call("finish_review", overview())["error"]
    journal.submit(dict(finding(ref), advisory="CVE-2025-1234"))
    assert journal.missing_standing() == []
    assert not journal.resolutions(tmp_path/"events.jsonl", inventory())
    journal.standing["W1"]["installed_version"] = "2.4.0"
    journal.record(dict(decision, disposition="fixed"))
    assert journal.resolutions(tmp_path/"events.jsonl", inventory())


def test_collect_all_record_errors(tmp_path):
    path = tmp_path / "research.jsonl"
    path.write_text('broken\n{"type":"finding"}\n{"type":"coverage"}\n')
    with pytest.raises(ReportInputError) as caught:
        _load_research(path, inventory())
    for line in (1, 2, 3):
        assert f"research line {line}" in str(caught.value)


def test_fetch_closes_only_matching_standing_item(journal, tmp_path):
    url = "https://vendor.example.test/notice"
    ref = next(iter(journal.call("fetch_index", {"url": url})))
    journal.record({
        "standing_id": "W1",
        "disposition": "not_affected",
        "verified_version": "2.4.1",
        "evidence_refs": [ref],
        "reason": "Vendor excludes this build",
    })
    path = tmp_path / "events.jsonl"

    def resolve(page, outcome="success"):
        events = [
            ("input.started", {"name": "webfetch"}),
            ("called", {"input": {"url": url}}),
            (outcome, {"content": page}),
        ]
        path.write_text("".join(
            json.dumps({"type": f"session.tool.{kind}", "data": {"id": "a", **data}}) + "\n"
            for kind, data in events
        ))
        return journal.resolutions(path, inventory())

    page = "Acme Web App 2.4.1 unaffected by CVE-2025-1234"
    assert not resolve(page, "failed")
    assert not resolve("Acme API unaffected by CVE-2025-1234")
    assert not resolve("Acme Web App unaffected by CVE-2025-9999")
    key = finding_key("web-app", "CVE-2025-1234")
    decisions = resolve(page)
    assert decisions == {key: "Vendor excludes this build"}
    remaining, resolved = orchestrate._reconcile_standing(
        {key: journal.standing["W1"]}, [], {}, {},
        orchestrate.Mapped(inventory(), [], [], {}), "2026-12-13", {"web-app"}, decisions,
    )
    assert not remaining
    assert resolved[0]["resolution"] == decisions[key]


@pytest.mark.parametrize(
    "snippet, receipt, accepted",
    [
        ("Fixed in 2.4.1.", None, True),
        ("Fixed in 2.4.1.", "CVE-2025-9999", True),
        ("Fixed in 2.4.1.", "UBUNTU-CVE-2025-1234", False),
        ("Fixed in 2.4.1.", "error", False),
        ("Not fixed in 2.4.1.", None, False),
        ("Fixed in 2.4.10.", None, False),
        ("x" * 583 + ". Fixed in 2.4.10.", None, False),
        ("Fixed in 2.4.1+rpt1.", None, False),
        ("See below.\n## [Other result](https://other.example/)\nFixed in 2.4.1.", None, False),
    ],
)
def test_shared_os_fix_needs_exact_evidence(journal, tmp_path, snippet, receipt, accepted):
    inv = inventory()
    inv.get_component("web-app").ecosystem = "OS"
    journal.standing["W1"].update(installed_version="2.4.0", fixed_version="2.4.1")
    if receipt == "error":
        journal.receipt_errors.add("web-app")
    elif receipt:
        journal.receipts["Rtest"] = ("web-app", receipt, URL2)
    events = _search("a", "CVE-2025-1234 fixed in 2.4.1", [("CVE-2025-1234", URL1)])
    events[-1]["data"]["content"][0]["text"] += "\n" + snippet
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    ref = next(iter(journal.call("search_index", events[-1]["data"])))
    journal.record({
        "standing_id": "W1", "verified_version": "2.4.1", "disposition": "fixed",
        "reason": "Upgraded", "evidence_refs": [ref],
    })
    assert bool(journal.resolutions(path, inv)) is accepted
    events[1]["data"]["input"]["query"] = "Acme API"
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    assert not journal.resolutions(path, inv)
    events[1]["data"]["input"]["query"] = "CVE-2025-1234"
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    journal.standing["W1"]["title"] = "CVE-2025-9876"
    assert not journal.resolutions(path, inv)


def test_ubuntu_notice_requires_matching_security_upload(journal, tmp_path):
    inv = inventory()
    inv.get_component("web-app").ecosystem = "OS"
    prior = journal.standing["W1"]
    prior.update(
        title="Library update", advisory="USN-1234-1",
        sources=["https://osv.dev/vulnerability/USN-1234-1"],
        impact="From the openssl package", installed_version="2.4.0", fixed_version="2.4.1",
    )
    journal.receipts["Rtest"] = ("web-app", "UBUNTU-CVE-2025-9999", URL2)
    events = _search("a", "openssl security", [("Package openssl", URL1)])
    path = tmp_path / "events.jsonl"
    ref = next(iter(journal.call("search_index", events[-1]["data"])))
    journal.record({
        "standing_id": "W1", "verified_version": "2.4.1", "disposition": "fixed",
        "reason": "Upgraded", "evidence_refs": [ref],
    })

    def resolve(upload):
        events[-1]["data"]["content"][0]["text"] = f"## [Package openssl]({URL1})\n{upload}"
        path.write_text("".join(json.dumps(event) + "\n" for event in events))
        return journal.resolutions(path, inv)

    upload = "openssl (2.4.1) noble-security;"
    assert not resolve(upload)  # Free text mentioning openssl is insufficient.
    source = inv.get_component("api-service")
    source.ecosystem = "OS"
    source.name = "openssl"
    source.version = "2.4.1"
    journal.standing["W2"] = dict(prior, component_id=source.id)
    assert not resolve(upload)  # Query attributed solely to a different instance.
    inv.get_component("edge-proxy").name = "openssl"  # Shared query across hosts.
    assert resolve(upload)
    assert not resolve("openssl (2.4.0) noble-security;")
    assert not resolve("other (2.4.1) noble-security;")
    assert not resolve("openssl (2.4.1) noble-proposed;")
    prior["fixed_version"] = "2.4.2"
    assert not resolve(upload)
    prior["fixed_version"] = "2.4.1"
    journal.receipts["Rnotice"] = ("web-app", "USN-1234-1", URL2)
    assert not resolve(upload)


def _resolve_package(
    journal, tmp_path, name, installed, fixed, title, url, excerpt, query="updates"
):
    inv = journal.inventory
    component = inv.get_component("web-app")
    component.name = name
    component.ecosystem = "OS"
    component.version = installed
    journal.standing["W1"].update(installed_version="old", fixed_version=fixed)
    events = _search("first", query, [(title, url)])
    events[-1]["data"]["content"][0]["text"] += "\n" + excerpt
    path = tmp_path / "events.jsonl"
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    ref = next(iter(journal.call("search_index", events[-1]["data"])))
    journal.record(
        {
            "standing_id": "W1",
            "verified_version": installed,
            "disposition": "fixed",
            "reason": "Upgraded",
            "evidence_refs": [ref],
        }
    )
    return journal.resolutions(path, inv)


@pytest.mark.parametrize(
    "version,accepted",
    [
        ("5:29.10.2-1~debian.13~trixie", True),
        ("5:29.10.10-1~ubuntu.24.04~noble", True),
        ("5:29.10.1-1~debian.13~trixie", True),
        ("5:29.10.0-1~debian.13~trixie", False),
        ("5:29.10.1~rc1", False),
        ("5:29.11.2", False),
        ("4:29.10.2", False),
    ],
)
def test_docker_fixed_threshold(journal, tmp_path, version, accepted):
    decision = _resolve_package(
        journal,
        tmp_path,
        "docker-ce",
        version,
        "5:29.10.1",
        "CVE-2025-1234",
        URL1,
        "| **Affected versions** | **Docker Engine before 29.10.1** and Moby ...",
    )
    assert bool(decision) is accepted


@pytest.mark.parametrize(
    "name, installed, target, accepted",
    [
        ("docker-ce", "5:29.10.2-1~debian.13~trixie", "5:29.10.1", True),
        ("docker-ce", "5:29.10.0-1~debian.13~trixie", "5:29.10.1", False),
        ("docker-ce", "5:29.10.2-1~debian.13~trixie", "29.10.1", False),  # No epoch.
        ("containerd.io", "2.4.4-1~ubuntu.24.04~noble", "2.4.4", True),
        ("containerd.io", "2.4.5-1~debian.13~trixie", "2.4.4", True),
        ("containerd.io", "2.4.3-1~debian.13~trixie", "2.4.4", False),
        ("containerd.io", "2.3.9-1~debian.13~trixie", "2.4.4", False),
        ("containerd.io", "2.4.4~rc1", "2.4.4", False),
        ("containerd.io", "2.4.4-1~ubuntu.24.04~noble", "not stated", False),
        ("containerd.io", "2.4.4-1~ubuntu.24.04~noble", "runc >=1.5.4 / 1.6.0", False),
    ],
)
def test_docker_packages_need_no_matching_sentence(
    journal, tmp_path, name, installed, target, accepted
):
    decision = _resolve_package(
        journal, tmp_path, name, installed, target,
        "CVE-2025-1234", URL1, "Release notes",
    )
    assert bool(decision) is accepted


@pytest.mark.parametrize(
    "installed,accepted",
    [
        ("2.39-0ubuntu8.13", True),
        ("2.39-0ubuntu8.14", True),
        ("2.39-0ubuntu8.9", False),
        ("2.39-0ubuntu9.14", False),
        ("2.39-0ubuntu8.13~rc1", False),
        ("2.39-0ubuntu8.13+rpt1", False),
    ],
)
def test_long_ubuntu_notice(journal, tmp_path, installed, accepted):
    url = "https://ubuntu.com/security/notices/USN-1234-1"
    text = (
        "intro " * 400
        + "CVE-2025-1234\n"
        + (
            r"|24\.04 LTS noble |[libc6](https://example.test/) – [2\.39-0ubuntu8.13](url) |"
        )
    )

    def resolve(excerpt):
        return _resolve_package(
            journal,
            tmp_path,
            "libc6",
            installed,
            "2.39-0ubuntu8.13",
            "Ubuntu notice",
            url,
            excerpt,
        )

    assert bool(resolve(text)) is accepted
    assert not resolve(text.replace("libc6", "other"))
    assert not resolve(text.replace("CVE-2025-1234", "CVE-2025-9999"))
    assert not resolve(
        text.replace("|24", "## [Other result](https://example.test/)\n|24")
    )


def test_repeated_url_does_not_transfer_evidence_between_hosts(journal, tmp_path):
    inv = journal.inventory
    inv.get_component("web-app").ecosystem = "OS"
    journal.standing["W1"].update(installed_version="2.4.0", fixed_version="2.4.1")
    first = _search("first", "CVE-2025-1234", [("CVE-2025-1234", URL1)])
    other = _search("other", "Acme API", [("CVE-2025-1234", URL1)])
    other[-1]["data"]["content"][0]["text"] += "\nFixed in 2.4.1."
    ref = next(iter(journal.call("search_index", first[-1]["data"])))
    journal.record({
        "standing_id": "W1", "verified_version": "2.4.1", "disposition": "fixed",
        "reason": "Upgraded", "evidence_refs": [ref],
    })
    path = tmp_path / "events.jsonl"
    for events in [first + other, other + first]:
        path.write_text("".join(json.dumps(event) + "\n" for event in events))
        assert not journal.resolutions(path, inv)
    other[1]["data"]["input"]["query"] = "CVE-2025-1234"
    path.write_text("".join(json.dumps(event) + "\n" for event in first + other))
    assert journal.resolutions(path, inv)


@pytest.mark.parametrize(
    "installed, title, source, accepted",
    [
        ("26.15.1-1nodesource1", "Node.js 26.15.1 fixes a parser bug", URL1, True),
        ("26.15.2-1nodesource1", "Node.js 26.15.1 fixes a parser bug", URL1, True),
        ("26.15.0-1nodesource1", "Node.js 26.15.1 fixes a parser bug", URL1, False),
        ("27.0.0-1nodesource1", "Node.js 26.15.1 fixes a parser bug", URL1, False),
        ("26.15.1-1nodesource1", "Node.js 26.15.10 fixes a parser bug", URL1, False),
        ("26.15.1-1nodesource1", "Node.js 26.15.1 released", URL1, False),
        ("26.15.1-1nodesource1", "Node.js 26.15.1 fixes a parser bug", URL2, False),
    ],
)
def test_nodesource_fix_from_cited_announcement(
    journal, tmp_path, installed, title, source, accepted
):
    journal.standing["W1"]["sources"] = [source.replace("https://", "http://")]
    decision = _resolve_package(
        journal, tmp_path, "nodejs", installed, "26.15.1", title, URL1, "Release notes"
    )
    assert bool(decision) is accepted


def test_findings_name_an_identifier_when_a_lookup_can_check_it(journal, tmp_path):
    ref = next(iter(journal.receipts))
    unnamed = dict(finding(ref), component_id="api-service")
    assert "advisory" not in unnamed
    with pytest.raises(ValueError, match="CVE-2025-9876"):
        journal.submit(unnamed)
    assert journal.submit(dict(unnamed, advisory="CVE-2025-9876")) == "F1"
    web = finding(search(journal, tmp_path))
    journal.receipt_status["web-app"] = "clean"
    with pytest.raises(ValueError, match="record a disclosure"):
        journal.submit(web)
    journal.receipt_status["web-app"] = "unchecked"  # No lookup exists for it.
    assert journal.submit(web) == "F2"
    # Unless its runtime package is the same software and was looked up.
    container = journal.inventory.get_component("web-app")
    container.ecosystem = "container"
    journal.inventory.components.append(
        container.model_copy(update={"id": "web-app-web-app", "ecosystem": "PyPI"})
    )
    journal.receipt_status["web-app-web-app"] = "clean"
    with pytest.raises(ValueError, match="record a disclosure"):
        journal.submit(dict(web, title="Reworded"))


@pytest.mark.parametrize(
    "name, version, target, accepted",
    [
        ("Linux kernel", "7.3.9-76070309-generic", "7.3.9 / mainline 7.4-rc6", True),
        ("Linux kernel", "7.3.9-76070309-generic", "7.3.7/7.3.8 (mainline); RHEL 5.14.0-741.35.1", True),
        ("Linux kernel", "7.3.9-76070309-generic", "7.3.11 (7.3.8 for one CVE)", False),
        ("Linux kernel", "7.3.9-76070309-generic", "7.3.8 for one, all in 7.3.11.", False),
        ("Linux kernel", "7.3.9-76070309-generic", "7.2.10 or 6.18.68", False),
        ("Linux kernel", "7.3.9-76070309-generic", "not stated", False),
        ("linux-image-rpi-v8", "1:6.18.71-1+rpt1", "6.18.71 or later", True),
        ("linux-image-rpi-v8", "1:6.18.65-1+rpt1", "6.18.65 (RPi >=6.18.71)", False),
        ("litellm", "1.115.0", "LiteLLM >= 1.113.3 (orjson replaced)", True),
        ("litellm", "1.113.2", "LiteLLM >= 1.113.3 (orjson replaced)", False),
        ("litellm", "1.115.0", ">=1.115", True),
        ("litellm", "1.115.0", ">=1.115.0rc1", False),
        ("litellm", "1.115.0", None, False),
        # Another product's release says nothing about this one.
        ("containerd.io", "2.4.4", "runc >=1.5.4 / 1.6.0", False),
    ],
)
def test_recorded_release_target(name, version, target, accepted):
    component = inventory().get_component("web-app")
    component.name, component.version = name, version
    assert _meets_target(component, target) is accepted


def test_recorded_target_still_needs_an_upgrade_and_a_fixed_decision(journal, tmp_path):
    ref = search(journal, tmp_path)
    inv = journal.inventory
    component = inv.get_component("web-app")
    component.name, component.ecosystem = "Linux kernel", "OS"
    component.version = "7.3.9-1-generic"
    journal.standing["W1"].update(fixed_version="7.3.9", installed_version="7.2.15-1-generic")
    decision = {
        "checked_component_ids": [], "disclosures": {}, "standing_id": "W1",
        "disposition": "fixed", "verified_version": "7.3.9-1-generic",
        "reason": "Upgraded", "evidence_refs": [ref],
    }

    def resolve(**change):
        journal.state["decisions"]["W1"] = dict(decision, **change)
        return bool(journal.resolutions(tmp_path / "events.jsonl", inv))

    assert resolve()
    assert not resolve(disposition="still_affected")
    assert not resolve(evidence_refs=["Sunknown"])
    journal.standing["W1"]["installed_version"] = "7.3.9-1-generic"
    assert not resolve()


@pytest.mark.parametrize(
    "title, cleaned",
    [
        ("W1: running main kernel", "running main kernel"),
        ("Standing W17 still affected 2026-12-23: libssl", "libssl"),
        ("Standing W15 reconfirmed 2026-12-24: sudo", "sudo"),
        ("W10/W11: runc", "runc"),
        ("W3C parser: overflow", "W3C parser: overflow"),
        ("Upgrade needed (W24)", "Upgrade needed (W24)"),
    ],
)
def test_review_numbers_leave_titles(title, cleaned):
    assert clean_title(title) == cleaned


def test_submitted_and_stored_titles_lose_review_numbers(journal, tmp_path):
    item = dict(finding(search(journal, tmp_path)), title="W1: Web App issue")
    assert journal.submit(item) == "F1"
    assert journal.state["findings"]["F1"]["title"] == "Web App issue"
    stored = {
        "old": {
            "component_id": "web-app", "title": "W3: Web App issue",
            "advisory": "CVE-2025-1234", "first_seen": "a", "last_checked": "b",
        }
    }
    items, _, _ = orchestrate._canonicalize_standing(stored)
    assert [row["title"] for row in items.values()] == ["Web App issue"]


def cut_off_runner(searched: bool, saved=()):
    """A runner that saves some work and then runs out of time."""

    def runner(config, inventory_path, run_dir, *, events_log, **_):
        events = _search("a", "Acme Web App updates", [("CVE-2025-1234", URL1)])
        lines = "".join(json.dumps(e) + "\n" for e in events) if searched else ""
        # Killed in the middle of writing an event.
        events_log.write_text(lines + '{"type": "session.to')
        journal = Journal(run_dir, events_log.parent, time.time() + 60)
        if searched:
            journal.call("search_index", events[-1]["data"])
        for method, data in saved:
            assert "error" not in journal.call(method, data)
        raise orchestrate.RunnerDeadline("Runner exited 4: deadline exceeded")

    return runner


def cut_off_run(tmp_path, runner):
    staging, archive = tmp_path / "staging", tmp_path / "archive"
    staging.mkdir()
    archive.mkdir()
    (archive / "inventory.json").write_text(json.dumps(INVENTORY))
    facts = {"attention": [], "components": {"api-service": {
        "receipt_status": "affected",
        "advisories": [{"id": "CVE-2025-9876", "url": URL2}],
    }}}
    pending = [{"component_id": "web-app", "title": "CVE-2025-1234"}]
    result = orchestrate.review_run(
        {}, staging, archive, facts, pending, runner, orchestrate.validate_run
    )
    return result, archive


def test_a_cut_off_review_publishes_what_it_saved(tmp_path):
    saved = [("submit_findings", {"findings": [finding(reference("S", URL1))]})]
    (validated, summary, resolutions, _), archive = cut_off_run(
        tmp_path, cut_off_runner(True, saved)
    )
    assert validated.incomplete
    assert [item.component_id for item in validated.report.findings] == ["web-app"]
    limitations = " ".join(validated.report.limitations)
    assert "api-service: Not reviewed: the run ran out of time." in limitations
    assert not resolutions and isinstance(summary["elapsed_ms"], int)
    assert (archive / "report.json").is_file()


def test_a_cut_off_review_leaves_unfiled_items_undecided(tmp_path):
    state = {}

    def runner(*args, events_log, **kwargs):
        sid = json.loads((args[2] / "standing.json").read_text())[0]["standing_id"]
        source = reference("S", URL1)
        decided = [("record_review", {
            "standing_id": sid, "disposition": "still_affected",
            "reason": "Still open", "evidence_refs": [source],
        })]
        state["run"] = events_log.parent
        cut_off_runner(True, decided)(*args, events_log=events_log, **kwargs)

    (validated, *_), archive = cut_off_run(tmp_path, runner)
    assert validated.report.findings == []
    assert validated.report.assessment == "inconclusive"
    assert json.loads((archive / "review.json").read_text())["decisions"] == {}


def test_a_cut_off_review_without_a_search_still_fails(tmp_path):
    with pytest.raises(orchestrate.OrchestrateError, match="deadline.*no partial report"):
        cut_off_run(tmp_path, cut_off_runner(False))
