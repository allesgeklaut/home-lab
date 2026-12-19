"""Regression tests for the handoff between standing state and daily review."""

import json
import time
from pathlib import Path

import pytest

from security_watch import orchestrate as app
from security_watch.review import Journal

from .helpers import URL1, URL2, inventory
from .test_orchestrate import dashboard_module, finding_report, run_once
from .test_review import finding, overview, search


@pytest.fixture
def baseline():
    inv = inventory()
    components = {
        cid: {
            "receipt_status": "clean",
            "advisories": [],
            "kev": [],
            "new": False,
            "changed": False,
            "due": False,
        }
        for cid in inv.component_ids()
    }
    components["web-app"].update(
        receipt_status="affected",
        advisories=[{"id": "A", "url": URL1}, {"id": "B", "url": URL2}],
    )
    facts = {"components": components, "attention": ["web-app"]}
    item = {
        "component_id": "web-app",
        "installed_version": "2.4.1",
        "title": "Earlier issue",
        "review_signature": app._review_signatures(inv, facts)["web-app"],
    }
    return inv, facts, {"old": item}


def scope(inv, facts, standing):
    scoped, skipped = app._review_scope(
        inv, facts, standing, app._review_signatures(inv, facts)
    )
    return scoped, [
        item for item in standing.values() if item["component_id"] not in skipped
    ]


@pytest.mark.parametrize(
    "change",
    [
        "version",
        "new_advisory",
        "fixed_version",
        "withdrawal",
        "kev",
        "error",
        "due",
        "changed",
        "new",
        "unknown",
        "missing_history",
        "other_finding",
        "missing_component",
    ],
)
def test_review_again_on_change_or_uncertainty(baseline, change):
    inv, facts, standing = baseline
    entry = facts["components"]["web-app"]
    if change == "version":
        inv.get_component("web-app").version = "2.4.2"
    elif change == "new_advisory":
        entry["advisories"].append({"id": "C", "url": URL2})
    elif change == "fixed_version":
        entry["advisories"][0]["fixed_version"] = "2.4.3"
    elif change == "withdrawal":
        entry.update(receipt_status="clean", advisories=[])
    elif change == "kev":
        entry["kev"].append({"cve": "CVE-2026-1234"})
    elif change == "error":
        entry.update(receipt_status="error", advisories=[])
    elif change == "unknown":
        standing["old"]["installed_version"] = "not stated"
    elif change == "missing_history":
        del standing["old"]["review_signature"]
    elif change == "other_finding":
        standing["second"] = dict(standing["old"], review_signature="different")
    elif change == "missing_component":
        inv.components.pop(0)
        del facts["components"]["web-app"]
    else:
        entry[change] = True
    assert scope(inv, facts, standing) == (facts, list(standing.values()))


def test_new_search_finding_on_carried_component(tmp_path, baseline):
    inv, facts, standing = baseline
    entry = facts["components"]["web-app"]
    entry.update(image="acme/web-app:latest", upstream="https://example.test/acme")
    standing["old"]["review_signature"] = app._review_signatures(inv, facts)["web-app"]
    entry["advisories"].reverse()
    scoped, pending = scope(*baseline)
    assert not pending and not scoped["attention"]
    carried = scoped["components"]["web-app"]
    assert carried["image"] == entry["image"]
    assert carried["upstream"] == entry["upstream"]
    assert len(facts["components"]["web-app"]["advisories"]) == 2
    for name, data in {
        "inventory": inv.model_dump(),
        "standing": pending,
        "facts": scoped,
    }.items():
        app._atomic_json(tmp_path / f"{name}.json", data)
    journal = Journal(tmp_path, tmp_path, time.time() + 60)
    assert not journal.required and not journal.standing
    ref = search(journal, tmp_path)
    assert journal.call(
        "finish_review", dict(overview(), assessment="no_actionable_findings")
    )["finished"]
    quiet = app.validate_run(
        journal.output,
        tmp_path / "inventory.json",
        tmp_path / "events.jsonl",
        facts=scoped,
    ).report
    assert not quiet.findings
    journal.submit(finding(ref))
    journal.record({"checked_component_ids": ["web-app"]})
    assert journal.call("finish_review", overview())["finished"]
    report = app.validate_run(
        journal.output,
        tmp_path / "inventory.json",
        tmp_path / "events.jsonl",
        facts=scoped,
    ).report
    assert report.findings[0].component_id == "web-app"
    assert app._match_standing(report.findings, standing) == ({}, {})


def test_quiet_run_preserves_dashboard_and_delivery_history(tmp_path):
    _, cfg, _ = run_once(tmp_path, notify=True, value=finding_report())
    state = Path(cfg["state_dir"])
    before = json.loads((state / "standing.json").read_text())
    delivered = (state / "notified.json").read_text()
    # Simulate the legacy state before signatures existed.
    legacy = {key: dict(item) for key, item in before.items()}
    for item in legacy.values():
        del item["review_signature"]
    app._atomic_json(state / "standing.json", legacy)
    quiet = finding_report().model_copy(
        update={"assessment": "no_actionable_findings", "findings": []}
    )
    for _ in range(2):
        _, _, calls = run_once(tmp_path, notify=True, value=quiet)
        assert not calls["notify"]
        assert json.loads((state / "standing.json").read_text()) == before
        assert (state / "notified.json").read_text() == delivered
        latest = json.loads((state / "latest.json").read_text())
        dashboard_module()._validate_report(latest)
        dashboard_module()._validate_transport_safe(latest)
        assert latest["assessment"] == "actionable_findings"
        assert len(latest["findings"]) == 1
        assert "Carried forward" in latest["findings"][0]["reason"]
        assert "Carried forward" in (state / "latest.md").read_text()
    _, _, calls = run_once(tmp_path, notify=True, value=finding_report())
    assert not calls["notify"]


@pytest.mark.parametrize(
    "outcome", ["fixed", "conflict", "uncertain", "still_affected"]
)
def test_upgrade_needs_verified_resolution(tmp_path, baseline, outcome):
    inv, facts, standing = baseline
    old = standing["old"]
    old.update(title="CVE-2025-1234", first_seen="yesterday")
    key = app._snapshot_key(old)
    standing = {key: old}
    inv.get_component("web-app").version = "2.4.2"
    entry = facts["components"]["web-app"]
    if outcome in {"conflict", "still_affected"}:
        entry["advisories"] = [{"id": "CVE-2025-1234", "url": URL2}]
    else:
        entry.update(receipt_status="clean", advisories=[])
    scoped, pending = scope(inv, facts, standing)
    for name, data in {
        "inventory": inv.model_dump(),
        "standing": pending,
        "facts": scoped,
    }.items():
        app._atomic_json(tmp_path / f"{name}.json", data)
    journal = Journal(tmp_path, tmp_path, time.time() + 60)
    ref = search(journal, tmp_path)
    journal.record(
        {
            "standing_id": "W1",
            "disposition": "fixed" if outcome == "conflict" else outcome,
            "verified_version": "2.4.2",
            "reason": "Checked updated version",
            "evidence_refs": [ref],
        }
    )
    resolutions = journal.resolutions(tmp_path / "events.jsonl", inv)
    findings = []
    if outcome == "still_affected":
        journal.submit(dict(finding(ref), advisory="CVE-2025-1234"))
        assert journal.call("finish_review", overview())["finished"]
        findings = app.validate_run(
            journal.output,
            tmp_path / "inventory.json",
            tmp_path / "events.jsonl",
            facts=scoped,
        ).report.findings
    after, resolved = app._reconcile_standing(
        standing,
        findings,
        *app._match_standing(findings, standing),
        app.Mapped(inv, [], [], {}),
        "today",
        set(inv.component_ids()),
        resolutions,
    )
    if outcome == "fixed":
        assert not after and len(resolved) == 1
    elif outcome == "still_affected":
        assert not resolved and after[key]["installed_version"] == "2.4.2"
        assert after[key]["first_seen"] == "yesterday"
    else:
        assert not resolved and after == standing
