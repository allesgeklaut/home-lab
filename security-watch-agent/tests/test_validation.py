from __future__ import annotations

import pytest

from security_watch.evidence import (
    EvidenceLedger,
    SearchResult,
    normalize_url,
)
from security_watch.models import Inventory
from security_watch.validation import ReportValidationError, validate_report

from .helpers import (
    URL1,
    URL2,
    inventory,
    ledger_with_evidence,
    ledger_with_full_coverage,
    report,
    report_payload,
    results,
)


def all_clear_payload() -> dict:
    return report_payload(
        assessment="no_actionable_findings",
        findings=[],
        checked_component_ids=["web-app", "api-service", "edge-proxy"],
        evidence_ids=["E1", "E2"],
        sources=[URL1, URL2],
    )


def zero_evidence_inconclusive_payload() -> dict:
    return report_payload(
        assessment="inconclusive",
        findings=[],
        checked_component_ids=[],
        evidence_ids=[],
        sources=[],
        limitations=["No usable search evidence was returned."],
    )


def test_valid_report_passes() -> None:
    validated = validate_report(report(), inventory(), ledger_with_evidence())
    assert validated.assessment == "actionable_findings"
    assert validated.findings[0].component_id == "web-app"


def test_invented_component_id_rejected() -> None:
    payload = report_payload()
    payload["findings"][0]["component_id"] = "ghost-service"
    with pytest.raises(ReportValidationError, match="unknown component ID"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_checked_invented_component_rejected() -> None:
    payload = report_payload(checked_component_ids=["web-app", "ghost-service"])
    with pytest.raises(ReportValidationError, match="checks unknown component IDs"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_unsupported_citation_rejected() -> None:
    payload = report_payload()
    payload["findings"][0]["sources"] = ["https://invented.example.test/not-in-ledger"]
    payload["sources"] = [URL1, URL2, "https://invented.example.test/not-in-ledger"]
    with pytest.raises(ReportValidationError, match="not present in its cited evidence"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_source_from_other_evidence_rejected() -> None:
    payload = report_payload()
    payload["findings"][0]["sources"] = [URL2]
    with pytest.raises(ReportValidationError, match="not present in its cited evidence"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_all_clear_without_evidence_rejected() -> None:
    payload = report_payload(
        assessment="no_actionable_findings",
        findings=[],
        checked_component_ids=["web-app", "api-service", "edge-proxy"],
        evidence_ids=["E1"],
        sources=[URL1],
    )
    with pytest.raises(ReportValidationError, match="no successful search evidence"):
        validate_report(report(**payload), inventory(), EvidenceLedger())


def test_all_clear_rejected_with_receipt_advisories() -> None:
    ledger = ledger_with_full_coverage()
    ledger.record_receipt(
        "api-service", "GHSA-aaaa-bbbb-cccc", URL2, "Receipt advisory."
    )
    with pytest.raises(ReportValidationError, match="advisory receipts exist"):
        validate_report(report(**all_clear_payload()), inventory(), ledger)


def test_all_clear_accepts_checked_claims_beyond_searched_evidence() -> None:
    # The free-agent design judges the report, not the workflow: checked ids
    # only need to exist in the inventory - no process attribution gate.
    ledger = EvidenceLedger()
    ledger.record_success("web app advisory", results(), component_id="web-app")
    ledger.record_success("api advisory", results(), component_id="api-service")
    validated = validate_report(
        report(**all_clear_payload()), inventory(), ledger
    )
    assert validated.assessment == "no_actionable_findings"


def test_all_clear_tolerates_failed_and_empty_searches() -> None:
    # Exploration is the agent's judgment: a failed or empty query no longer
    # blocks an all-clear as long as one successful search exists and no
    # receipt-affected instance went unreported.
    ledger = ledger_with_full_coverage()
    ledger.record_failure("failed query", "upstream unavailable", component_id="web-app")
    ledger.record_success("empty query", [], component_id="api-service")
    validated = validate_report(
        report(**all_clear_payload()), inventory(), ledger
    )
    assert validated.assessment == "no_actionable_findings"


def test_all_clear_accepted_with_clean_successful_evidence() -> None:
    validated = validate_report(
        report(**all_clear_payload()), inventory(), ledger_with_full_coverage()
    )
    assert validated.assessment == "no_actionable_findings"
    assert validated.findings == []


def test_all_clear_for_large_inventory_checks_every_component() -> None:
    # Regression: a no_actionable_findings report must list every inventory
    # component in checked_component_ids. The schema cap once lagged the
    # inventory ceiling at 50, so an inventory above 50 components could not
    # produce a structurally valid all-clear.
    from security_watch.models import Inventory, InventoryComponent

    ids = [f"svc-{index:03d}" for index in range(1, 61)]
    inventory = Inventory(
        schema_version=1,
        environment="test",
        components=[
            InventoryComponent(
                id=component_id,
                name=f"Service {component_id}",
                version="1.0.0",
                ecosystem="other",
            )
            for component_id in ids
        ],
    )
    ledger = EvidenceLedger()
    for component_id in ids:
        ledger.record_success(
            f"{component_id} advisory",
            [
                SearchResult(
                    title=f"{component_id} advisory",
                    url=f"https://advisories.example.test/{component_id}",
                )
            ],
            component_id=component_id,
        )
    payload = report_payload(
        assessment="no_actionable_findings",
        findings=[],
        checked_component_ids=ids,
        evidence_ids=["E1"],
        sources=["https://advisories.example.test/svc-001"],
    )
    validated = validate_report(report(**payload), inventory, ledger)
    assert validated.assessment == "no_actionable_findings"
    assert validated.checked_component_ids == ids


def test_actionable_without_findings_rejected() -> None:
    payload = report_payload(assessment="actionable_findings", findings=[])
    with pytest.raises(ReportValidationError, match="requires at least one finding"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_actionable_without_any_search_rejected() -> None:
    with pytest.raises(ReportValidationError, match="no search tool/backend attempt"):
        validate_report(report(), inventory(), EvidenceLedger())


def test_inconclusive_with_findings_rejected() -> None:
    payload = report_payload(assessment="inconclusive")
    with pytest.raises(ReportValidationError, match="cannot contain findings"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_inconclusive_zero_evidence_allowed_after_failed_search() -> None:
    ledger = EvidenceLedger()
    ledger.record_failure("failed query", "upstream unavailable", component_id="web-app")
    validated = validate_report(
        report(**zero_evidence_inconclusive_payload()), inventory(), ledger
    )
    assert validated.assessment == "inconclusive"
    assert validated.checked_component_ids == []
    assert validated.evidence_ids == []
    assert validated.sources == []


def test_inconclusive_zero_evidence_allowed_after_empty_search() -> None:
    ledger = EvidenceLedger()
    ledger.record_success("empty query", [], component_id="web-app")
    validated = validate_report(
        report(**zero_evidence_inconclusive_payload()), inventory(), ledger
    )
    assert validated.assessment == "inconclusive"


def test_inconclusive_zero_evidence_requires_an_attempt() -> None:
    with pytest.raises(ReportValidationError, match="no search tool/backend attempt"):
        validate_report(
            report(**zero_evidence_inconclusive_payload()),
            inventory(),
            EvidenceLedger(),
        )


def test_finding_evidence_must_be_at_report_level() -> None:
    payload = report_payload()
    payload["findings"][0]["evidence_ids"] = ["E2"]
    payload["findings"][0]["sources"] = [URL2]
    # E2 exists in the ledger but is not listed in the report's evidence_ids.
    payload["evidence_ids"] = ["E1"]
    payload["sources"] = [URL1]
    with pytest.raises(ReportValidationError, match="not listed at the report level"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_duplicate_finding_rejected() -> None:
    payload = report_payload()
    payload["findings"].append(dict(payload["findings"][0]))
    with pytest.raises(ReportValidationError, match="duplicates an earlier finding"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_duplicate_advisory_identity_rejected() -> None:
    first = dict(report_payload()["findings"][0])
    first["advisory"] = "GHSA-aaaa-bbbb-cccc"
    second = dict(first)
    second["title"] = "Reworded finding for the same advisory"
    payload = report_payload()
    payload["findings"] = [first, second]
    with pytest.raises(ReportValidationError, match="duplicates an earlier finding"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_duplicate_title_without_advisory_is_case_insensitive() -> None:
    first = dict(report_payload()["findings"][0])
    first["title"] = "Same issue"
    second = dict(first)
    second["title"] = "  same ISSUE "
    payload = report_payload()
    payload["findings"] = [first, second]
    with pytest.raises(ReportValidationError, match="duplicates an earlier finding"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_finding_component_must_be_checked_or_receipt_covered() -> None:
    payload = report_payload(checked_component_ids=["api-service", "edge-proxy"])
    with pytest.raises(
        ReportValidationError, match="neither checked nor receipt-covered"
    ):
        validate_report(report(**payload), inventory(), ledger_with_full_coverage())


def test_finding_on_receipt_covered_component_needs_no_search() -> None:
    # A collector receipt is verified deterministic evidence: the finding
    # may rest on it without a component search. The news scan still has to
    # run, so the ledger carries one unrelated successful search.
    ledger = EvidenceLedger()
    ledger.record_success("recent CVE advisories news scan", results())
    ledger.record_receipt("web-app", "GHSA-aaaa-bbbb-cccc", URL1, "Receipt advisory.")
    payload = report_payload(
        checked_component_ids=[],
        evidence_ids=["E1"],
        sources=[URL1],
    )
    payload["findings"][0]["advisory"] = "GHSA-aaaa-bbbb-cccc"
    validated = validate_report(report(**payload), inventory(), ledger)
    assert validated.findings[0].component_id == "web-app"
    assert validated.checked_component_ids == []


def test_receipt_affected_component_without_finding_rejected() -> None:
    ledger = ledger_with_full_coverage()
    ledger.record_receipt(
        "api-service", "GHSA-aaaa-bbbb-cccc", URL2, "Receipt advisory."
    )
    # The default finding covers web-app only; the receipt-affected
    # api-service has no finding.
    with pytest.raises(
        ReportValidationError, match="without a finding or disclosure"
    ):
        validate_report(report(**report_payload()), inventory(), ledger)


def test_receipt_gate_requires_finding_or_disclosure() -> None:
    # Twelve receipt-affected components and no finding cap: the report
    # must account for every one - a finding naming it, or an explicit
    # disclosure in the limitations. Nothing affected may be silently
    # dropped.
    ledger = EvidenceLedger()
    ledger.record_success("sweep", results(), component_id="web-app")
    affected = [f"comp-{index:02d}" for index in range(12)]
    urls = {
        component_id: f"https://advisories.example.test/{component_id}"
        for component_id in affected
    }
    for index, component_id in enumerate(affected):
        ledger.record_receipt(
            component_id, f"GHSA-aaaa-bbbb-00{index}", urls[component_id], "Receipt advisory."
        )
    many = Inventory.model_validate(
        {
            "schema_version": 1,
            "environment": "test",
            "components": [
                {
                    "id": component_id,
                    "name": component_id,
                    "version": "1.0.0",
                    "ecosystem": "PyPI",
                }
                for component_id in affected
            ],
        }
    )
    def receipt_finding(component_id: str, evidence_id: str) -> dict:
        return {
            "component_id": component_id,
            "title": f"Receipt advisory affects {component_id}",
            "severity": "high",
            "status": "confirmed",
            "sources": [urls[component_id]],
            "impact": "Synthetic impact.",
            "recommendation": "Upgrade.",
            "uncertainty": "Receipt-backed.",
            "evidence_ids": [evidence_id],
        }

    # The sweep search records E1/E2 (its two results); the receipts
    # follow, so E3..E14 map to comp-00..comp-11.
    ordered = sorted(affected)
    findings = [
        receipt_finding(component_id, f"E{index + 3}")
        for index, component_id in enumerate(ordered)
    ]
    # A finding for every affected instance validates - there is no cap
    # left to hit.
    validate_report(
        report(
            **report_payload(
                findings=findings,
                checked_component_ids=[],
                evidence_ids=["E1", "E2"] + [f"E{index + 3}" for index in range(12)],
                sources=[urls[component_id] for component_id in ordered],
            )
        ),
        many,
        ledger,
    )

    # Dropping one finding without disclosing the instance fails.
    eleven = findings[:-1]
    with pytest.raises(
        ReportValidationError, match="without a finding or disclosure"
    ):
        validate_report(
            report(
                **report_payload(
                    findings=eleven,
                    checked_component_ids=[],
                    evidence_ids=["E1", "E2"] + [f"E{index + 3}" for index in range(11)],
                    sources=[urls[component_id] for component_id in ordered[:-1]],
                )
            ),
            many,
            ledger,
        )

    # Naming the dropped instance in the limitations accounts for it.
    deferred = ordered[-1]
    validate_report(
        report(
            **report_payload(
                findings=eleven,
                checked_component_ids=[],
                evidence_ids=["E1", "E2"] + [f"E{index + 3}" for index in range(11)],
                sources=[urls[component_id] for component_id in ordered[:-1]],
                limitations=[
                    f"{deferred} is covered by the comp-00 family finding."
                ],
            )
        ),
        many,
        ledger,
    )


def test_receipt_error_requires_finding_or_disclosure() -> None:
    # A failed receipt lookup is accounted for like an affected one: a
    # finding naming it, or an explicit disclosure in the limitations.
    # An all-clear over silent receipt errors is not publishable.
    ledger = ledger_with_evidence()
    ledger.record_receipt_error("api-service")

    # All-clear with an undisclosed receipt error fails.
    with pytest.raises(
        ReportValidationError, match="without a finding or disclosure"
    ):
        validate_report(report(**all_clear_payload()), inventory(), ledger)

    # Disclosing the failed lookup in the limitations makes the all-clear
    # honest and publishable.
    validate_report(
        report(
            **report_payload(
                assessment="no_actionable_findings",
                findings=[],
                checked_component_ids=["web-app", "api-service", "edge-proxy"],
                evidence_ids=["E1", "E2"],
                sources=[URL1, URL2],
                limitations=[
                    "api-service receipt lookup failed this run; "
                    "verified clean by search."
                ],
            )
        ),
        inventory(),
        ledger,
    )

    # The agent may also research the errored instance itself and report
    # what it found; the receipt error puts the component in scope.
    validate_report(
        report(
            **report_payload(
                findings=[
                    {
                        "component_id": "api-service",
                        "title": "Receipt lookup failed; researched advisory applies",
                        "severity": "medium",
                        "status": "possible",
                        "sources": [URL1],
                        "evidence_ids": ["E1"],
                        "impact": "Synthetic impact.",
                        "recommendation": "Upgrade.",
                        "uncertainty": "Receipt evidence unavailable this run.",
                    }
                ],
                checked_component_ids=[],
            )
        ),
        inventory(),
        ledger,
    )


def test_receipt_advisory_finding_accepted_via_citation() -> None:
    ledger = ledger_with_full_coverage()
    ledger.record_receipt(
        "api-service", "GHSA-aaaa-bbbb-cccc", URL2, "Receipt advisory."
    )
    payload = report_payload(
        findings=[
            {
                "component_id": "api-service",
                "title": "Receipt advisory affects Acme API",
                "severity": "high",
                "status": "confirmed",
                "sources": [URL2],
                "impact": "Synthetic impact.",
                "recommendation": "Upgrade.",
                "uncertainty": "Collector receipt.",
                "advisory": "GHSA-aaaa-bbbb-cccc",
                "installed_version": "1.8.0",
                "affected_versions": ">= 1.8.0, < 1.9.0",
                "fixed_version": "1.9.0",
                "exploited": "unknown",
                "confidence": "high",
                "evidence_ids": ["E2"],
            }
        ],
        checked_component_ids=["web-app", "api-service", "edge-proxy"],
        sources=[URL1, URL2],
    )
    validated = validate_report(report(**payload), inventory(), ledger)
    assert validated.findings[0].advisory == "GHSA-aaaa-bbbb-cccc"


def test_empty_ledger_with_cited_ids_rejected() -> None:
    with pytest.raises(ReportValidationError, match="not recorded by the search tool"):
        validate_report(report(), inventory(), EvidenceLedger())


def test_unknown_evidence_id_rejected() -> None:
    payload = report_payload(evidence_ids=["E99"], sources=[URL1])
    payload["findings"][0]["evidence_ids"] = ["E99"]
    with pytest.raises(ReportValidationError, match="not recorded by the search tool"):
        validate_report(report(**payload), inventory(), ledger_with_evidence())


def test_empty_results_do_not_support_a_report() -> None:
    ledger = EvidenceLedger()
    ledger.record_success("empty query", [], component_id="web-app")
    with pytest.raises(ReportValidationError, match="no successful search evidence"):
        validate_report(report(), inventory(), ledger)


def test_schema_rejects_missing_limitations() -> None:
    from pydantic import ValidationError

    from security_watch.models import SecurityReport

    payload = report_payload()
    del payload["limitations"]
    with pytest.raises(ValidationError):
        SecurityReport.model_validate(payload)


def test_schema_rejects_finding_without_sources() -> None:
    from pydantic import ValidationError

    from security_watch.models import SecurityReport

    no_sources = report_payload()
    no_sources["findings"][0]["sources"] = []
    with pytest.raises(ValidationError):
        SecurityReport.model_validate(no_sources)


def test_schema_accepts_checked_ids_above_legacy_fifty_cap() -> None:
    # Regression: checked_component_ids kept a 50-item cap after the inventory
    # ceiling rose to MAX_COMPONENTS, so an all-clear for an inventory above
    # 50 components was structurally impossible to write.
    from security_watch.models import SecurityReport

    ids = [f"svc-{index:03d}" for index in range(1, 52)]
    payload = report_payload(
        assessment="inconclusive",
        findings=[],
        checked_component_ids=ids,
        evidence_ids=[],
        sources=[],
    )
    validated = SecurityReport.model_validate(payload)
    assert validated.checked_component_ids == ids


def test_schema_checked_ids_share_the_inventory_ceiling() -> None:
    from pydantic import ValidationError

    from security_watch.models import MAX_COMPONENTS, SecurityReport

    ids = [f"svc-{index:03d}" for index in range(1, MAX_COMPONENTS + 1)]
    validated = SecurityReport.model_validate(
        report_payload(checked_component_ids=ids)
    )
    assert len(validated.checked_component_ids) == MAX_COMPONENTS

    overflow = ids + ["svc-overflow"]
    with pytest.raises(ValidationError):
        SecurityReport.model_validate(
            report_payload(checked_component_ids=overflow)
        )


def test_ledger_urls_are_normalized() -> None:
    ledger = EvidenceLedger()
    ledger.record_success(
        "q",
        [results()[0], results()[0]],
        component_id="web-app",
    )
    assert ledger.calls == 1
    assert len(ledger.evidence) == 1
    assert ledger.evidence[0].evidence_id == "E1"
    assert ledger.evidence[0].url == URL1


def test_normalize_url_uses_httpurl_canonicalization() -> None:
    assert normalize_url("https://example.test:443/x") == "https://example.test/x"
    assert normalize_url("http://example.test:80/x") == "http://example.test/x"
    assert (
        normalize_url("https://bücher.example/x")
        == "https://xn--bcher-kva.example/x"
    )
    assert normalize_url("https://faß.de/advisory") == "https://xn--fa-hia.de/advisory"
    assert (
        normalize_url("https://example.com/über")
        == "https://example.com/%C3%BCber"
    )
    assert (
        normalize_url("https://example.com/a/../advisory")
        == "https://example.com/advisory"
    )
    assert normalize_url("https://user:pass@example.test/x") is None
    assert normalize_url("https://user@example.test/x") is None
    assert normalize_url("file:///etc/passwd") is None
    assert normalize_url("https:///path") is None
    assert normalize_url("https://example.com/" + "a" * 3000) is None
    # Raw length fits, but percent-encoding expands past the bound.
    assert normalize_url("https://example.com/" + "ü" * 1000) is None


def test_default_port_url_matches_report() -> None:
    ledger = EvidenceLedger()
    ledger.record_success(
        "q",
        [
            SearchResult(
                title="Default port",
                url="https://advisories.example.test:443/web-app-1",
            )
        ],
        component_id="web-app",
    )
    payload = report_payload(evidence_ids=["E1"], sources=[URL1])
    payload["findings"][0]["sources"] = [URL1]
    validated = validate_report(report(**payload), inventory(), ledger)
    assert str(validated.sources[0]) == URL1


def test_idn_url_matches_report() -> None:
    ledger = EvidenceLedger()
    ledger.record_success(
        "q",
        [
            SearchResult(
                title="IDN",
                url="https://bücher.example/advisory",
            )
        ],
        component_id="web-app",
    )
    payload = report_payload(
        evidence_ids=["E1"],
        sources=["https://xn--bcher-kva.example/advisory"],
    )
    payload["findings"][0]["sources"] = ["https://xn--bcher-kva.example/advisory"]
    validated = validate_report(report(**payload), inventory(), ledger)
    assert str(validated.sources[0]) == "https://xn--bcher-kva.example/advisory"


def test_fass_idn_url_matches_report() -> None:
    ledger = EvidenceLedger()
    ledger.record_success(
        "q",
        [SearchResult(title="IDN", url="https://faß.de/advisory")],
        component_id="web-app",
    )
    assert ledger.evidence[0].url == "https://xn--fa-hia.de/advisory"
    payload = report_payload(
        evidence_ids=["E1"],
        sources=["https://faß.de/advisory"],
    )
    payload["findings"][0]["sources"] = ["https://faß.de/advisory"]
    validated = validate_report(report(**payload), inventory(), ledger)
    assert str(validated.sources[0]) == "https://xn--fa-hia.de/advisory"


def test_unicode_path_url_matches_report() -> None:
    ledger = EvidenceLedger()
    ledger.record_success(
        "q",
        [SearchResult(title="Unicode path", url="https://example.com/über")],
        component_id="web-app",
    )
    assert ledger.evidence[0].url == "https://example.com/%C3%BCber"
    payload = report_payload(
        evidence_ids=["E1"],
        sources=["https://example.com/über"],
    )
    payload["findings"][0]["sources"] = ["https://example.com/über"]
    validated = validate_report(report(**payload), inventory(), ledger)
    assert str(validated.sources[0]) == "https://example.com/%C3%BCber"


def test_dot_segment_url_matches_report() -> None:
    ledger = EvidenceLedger()
    ledger.record_success(
        "q",
        [SearchResult(title="Dot segments", url="https://example.com/a/../advisory")],
        component_id="web-app",
    )
    assert ledger.evidence[0].url == "https://example.com/advisory"
    payload = report_payload(
        evidence_ids=["E1"],
        sources=["https://example.com/a/../advisory"],
    )
    payload["findings"][0]["sources"] = ["https://example.com/a/../advisory"]
    validated = validate_report(report(**payload), inventory(), ledger)
    assert str(validated.sources[0]) == "https://example.com/advisory"


def test_credentials_url_rejected() -> None:
    ledger = EvidenceLedger()
    ledger.record_success(
        "q",
        [SearchResult(title="Credentials", url="https://example.test/advisory")],
        component_id="web-app",
    )
    payload = report_payload(
        evidence_ids=["E1"],
        sources=["https://user:pass@example.test/advisory"],
    )
    payload["findings"][0]["sources"] = ["https://user:pass@example.test/advisory"]
    with pytest.raises(ReportValidationError, match="not a canonical http"):
        validate_report(report(**payload), inventory(), ledger)
