"""Local report validation against the inventory and evidence ledger."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .evidence import EvidenceLedger, normalize_url
from .identity import finding_key
from .models import Inventory, SecurityReport


class ReportValidationError(ValueError):
    """The model's report is structurally valid but not supported by evidence."""


def _brief(values: set[str], limit: int = 5) -> str:
    ordered = sorted(values)
    shown = ", ".join(ordered[:limit])
    if len(ordered) > limit:
        shown += f", ... (+{len(ordered) - limit})"
    return shown


def _canonical_sources(sources: Iterable[object]) -> tuple[set[str], set[str]]:
    """Return canonical URLs and raw values that are not acceptable http(s)."""

    canonical: set[str] = set()
    invalid: set[str] = set()
    for source in sources:
        raw = str(source)
        normalized = normalize_url(raw)
        if normalized is None:
            invalid.add(raw)
        else:
            canonical.add(normalized)
    return canonical, invalid


def validate_report(
    report: SecurityReport,
    inventory: Inventory,
    ledger: EvidenceLedger,
    *,
    finding_lines: list[int] | None = None,
) -> SecurityReport:
    """Judge the report's honesty, never the agent's workflow.

    The ledger is the only source of provenance. Model-authored prose, URLs,
    and evidence IDs are never trusted on their own; every citation must
    resolve to a recorded search result or a collector receipt. Receipts
    are deterministic collector facts: findings may rest on them without a
    search, and every receipt-affected instance and every failed receipt
    lookup must be accounted for - reported in a finding, or explicitly
    named in the limitations; nothing affected may be silently dropped. An
    all-clear requires at least one
    successful search and no receipt-affected instance. How the agent
    worked - queries, order, coverage of any "attention" list - is its own
    judgment and is not gated here.
    """

    errors: list[str] = []
    inventory_ids = set(inventory.component_ids())
    checked = report.checked_component_ids
    checked_set = set(checked)
    receipt_components = ledger.receipt_component_ids
    receipt_error_components = ledger.receipt_error_component_ids

    if ledger.calls < 1:
        errors.append("no search tool/backend attempt was recorded for this run")
    if ledger.successful_calls < 1 and report.assessment != "inconclusive":
        errors.append("no successful search evidence was recorded for this run")

    if report.assessment == "no_actionable_findings":
        receipt_advisories = ledger.receipt_advisories()
        if receipt_advisories:
            listed = ", ".join(
                f"{advisory_id} ({next(iter(components))})"
                for advisory_id, components in sorted(receipt_advisories.items())[:5]
            )
            errors.append(
                "no_actionable_findings is not allowed while advisory receipts "
                f"exist; report them as findings instead: {listed}"
            )

    covered_components = {finding.component_id for finding in report.findings}
    # No finding cap: every receipt-affected instance and every failed
    # receipt lookup must be accounted for - a finding naming it, or an
    # explicit disclosure naming it in the limitations. Nothing affected
    # or errored may be silently dropped.
    accounted_scope = receipt_components | receipt_error_components
    disclosed_receipts = {
        component_id
        for component_id in accounted_scope - covered_components
        if any(re.search(rf"(?<![a-z0-9._-]){re.escape(component_id)}(?![a-z0-9_-]|\.[a-z0-9])", limitation)
               for limitation in report.limitations)
    }
    unaccounted_receipts = accounted_scope - covered_components - disclosed_receipts
    if unaccounted_receipts:
        errors.append(
            "receipt-affected or receipt-error instances without a finding "
            f"or disclosure: {_brief(unaccounted_receipts)}"
        )

    if len(checked) != len(checked_set):
        errors.append("checked_component_ids contains duplicates")
    unknown_checked = checked_set - inventory_ids
    if unknown_checked:
        errors.append(f"report checks unknown component IDs: {_brief(unknown_checked)}")

    top_evidence_ids = report.evidence_ids
    top_evidence_set = set(top_evidence_ids)
    if len(top_evidence_ids) != len(top_evidence_set):
        errors.append("evidence_ids contains duplicates")
    unknown_evidence = top_evidence_set - ledger.evidence_ids
    if unknown_evidence:
        errors.append(
            f"report cites evidence IDs not recorded by the search tool: {_brief(unknown_evidence)}"
        )

    top_sources, invalid_top_sources = _canonical_sources(report.sources)
    if invalid_top_sources:
        errors.append(
            "report cites a URL that is not a canonical http(s) URL: "
            f"{_brief(invalid_top_sources)}"
        )
    allowed_top_urls = ledger.urls_for(top_evidence_set)
    unsupported_top = top_sources - allowed_top_urls
    if unsupported_top:
        errors.append(
            f"report cites URLs not present in its cited tool evidence: {_brief(unsupported_top)}"
        )

    if report.assessment == "actionable_findings" and not report.findings:
        errors.append("actionable_findings requires at least one finding")
    if report.assessment in {"no_actionable_findings", "inconclusive"} and report.findings:
        errors.append(f"{report.assessment} cannot contain findings")

    seen_findings: set[str] = set()
    seen_titles: set[tuple[str, str]] = set()
    for index, finding in enumerate(report.findings, start=1):
        label = f"finding {index}"
        if finding_lines is not None:
            label = f"research line {finding_lines[index - 1]}"
        if finding.component_id not in inventory_ids:
            errors.append(f"{label} uses unknown component ID: {finding.component_id}")
        if (
            finding.component_id not in checked_set
            and finding.component_id not in receipt_components
            and finding.component_id not in receipt_error_components
        ):
            errors.append(
                f"{label} component is neither checked nor receipt-covered: "
                f"{finding.component_id}"
            )

        finding_evidence = set(finding.evidence_ids)
        if len(finding.evidence_ids) != len(finding_evidence):
            errors.append(f"{label} evidence_ids contains duplicates")
        unknown_finding_evidence = finding_evidence - top_evidence_set
        if unknown_finding_evidence:
            errors.append(
                f"{label} cites evidence IDs not listed at the report level: "
                f"{_brief(unknown_finding_evidence)}"
            )

        finding_sources, invalid_finding_sources = _canonical_sources(finding.sources)
        if invalid_finding_sources:
            errors.append(
                f"{label} cites a URL that is not a canonical http(s) URL: "
                f"{_brief(invalid_finding_sources)}"
            )
        allowed_finding_urls = ledger.urls_for(finding_evidence)
        unsupported_finding = finding_sources - allowed_finding_urls
        if unsupported_finding:
            errors.append(
                f"{label} cites URLs not present in its cited evidence: "
                f"{_brief(unsupported_finding)}"
            )
        missing_top_sources = finding_sources - top_sources
        if missing_top_sources:
            errors.append(
                f"{label} sources are missing from the report-level sources: "
                f"{_brief(missing_top_sources)}"
            )

        identity = finding_key(finding.component_id, finding.title, finding.advisory)
        normalized_title = (finding.component_id, finding.title.strip().lower())
        duplicate = identity in seen_findings or normalized_title in seen_titles
        if duplicate:
            errors.append(f"{label} duplicates an earlier finding")
        seen_findings.add(identity)
        seen_titles.add(normalized_title)

        for field in (
            "advisory",
            "installed_version",
            "affected_versions",
            "fixed_version",
        ):
            value = getattr(finding, field)
            if value is not None and not value.strip():
                errors.append(f"{label} has a blank {field}")
        if finding.exploited is not None and finding.exploited not in {
            "yes",
            "no",
            "unknown",
        }:
            errors.append(f"{label} has an invalid exploited value")
        if finding.confidence is not None and finding.confidence not in {
            "high",
            "medium",
            "low",
        }:
            errors.append(f"{label} has an invalid confidence value")

    if errors:
        if finding_lines is not None:
            errors.sort(key=lambda message: not message.startswith("research line "))
        raise ReportValidationError("; ".join(errors))
    return report
