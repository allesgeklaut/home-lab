"""Validated data shapes for the Security Watch prototype.

The inventory is deliberately small and host-free: it describes software
components, not machines, paths, users, or shell access.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

COMPONENT_ID_PATTERN = r"^[a-z][a-z0-9._-]{1,63}$"
EVIDENCE_ID_PATTERN = r"^E[1-9][0-9]{0,3}$"
# Hard ceiling for the prompt-facing component list; orchestrate.json's
# max_components is the working knob and clamps to this value.
MAX_COMPONENTS = 200

ComponentId = Annotated[str, Field(pattern=COMPONENT_ID_PATTERN)]
EvidenceId = Annotated[str, Field(pattern=EVIDENCE_ID_PATTERN)]


class InventoryComponent(BaseModel):
    """One software component in a sanitized inventory."""

    model_config = ConfigDict(extra="forbid")

    id: ComponentId
    name: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=80)
    ecosystem: Literal["npm", "PyPI", "container", "OS", "other"]
    notes: str | None = Field(default=None, max_length=300)


class Inventory(BaseModel):
    """A sanitized, bounded inventory supplied by the CLI."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    environment: str = Field(min_length=1, max_length=80)
    components: list[InventoryComponent] = Field(min_length=1, max_length=MAX_COMPONENTS)

    @field_validator("components")
    @classmethod
    def _unique_component_ids(cls, value: list[InventoryComponent]) -> list[InventoryComponent]:
        ids = [component.id for component in value]
        if len(ids) != len(set(ids)):
            raise ValueError("component ids must be unique")
        return value

    def component_ids(self) -> list[str]:
        return [component.id for component in self.components]

    def get_component(self, component_id: str) -> InventoryComponent | None:
        for component in self.components:
            if component.id == component_id:
                return component
        return None


class Finding(BaseModel):
    """One evidence-backed security finding."""

    model_config = ConfigDict(extra="forbid")

    component_id: ComponentId
    title: str = Field(min_length=1, max_length=200)
    severity: Literal["critical", "high", "medium", "low", "info"]
    status: Literal["confirmed", "possible", "unverified"]
    evidence_ids: list[EvidenceId] = Field(default_factory=list, max_length=8)
    sources: list[HttpUrl] = Field(min_length=1, max_length=8)
    impact: str = Field(min_length=1, max_length=1000)
    recommendation: str = Field(min_length=1, max_length=1000)
    uncertainty: str = Field(min_length=1, max_length=1000)
    advisory: str | None = Field(default=None, min_length=1, max_length=120)
    installed_version: str | None = Field(default=None, min_length=1, max_length=120)
    affected_versions: str | None = Field(default=None, min_length=1, max_length=200)
    fixed_version: str | None = Field(default=None, min_length=1, max_length=120)
    exploited: Literal["yes", "no", "unknown"] | None = None
    confidence: Literal["high", "medium", "low"] | None = None


class ReportOverview(BaseModel):
    """Run-level judgments submitted by the research agent."""

    model_config = ConfigDict(extra="forbid")

    assessment: Literal[
        "actionable_findings",
        "no_actionable_findings",
        "inconclusive",
    ]
    summary: str = Field(min_length=1, max_length=2000)
    sources: list[HttpUrl] = Field(default_factory=list, max_length=400)
    limitations: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        min_length=1,
        max_length=MAX_COMPONENTS + 10,
    )
    research_notes: str = Field(min_length=1, max_length=2000)


class SecurityReport(ReportOverview):
    """Final report assembled from the submitted research and evidence."""

    # Findings are gated by honesty, not a count: each names a real
    # instance and duplicates are rejected, so the inventory ceiling is
    # the structural bound.
    findings: list[Finding] = Field(default_factory=list, max_length=MAX_COMPONENTS)
    # An all-clear report must check every inventory component, so the checked
    # list shares the inventory ceiling instead of the legacy 50-item cap.
    checked_component_ids: list[ComponentId] = Field(
        default_factory=list, max_length=MAX_COMPONENTS
    )
    # Sized to hold the deduplicated union of per-finding citations for an
    # uncapped findings list; the per-finding lists stay tight (8 each).
    evidence_ids: list[EvidenceId] = Field(default_factory=list, max_length=400)
