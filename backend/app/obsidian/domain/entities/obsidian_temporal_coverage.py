"""Internal temporal coverage evidence and explicit serialized contracts."""

from dataclasses import dataclass
from typing import TypedDict

from app.obsidian.domain.event_enum.obsidian_enums import TemporalCoverageState


class TemporalCoverageRowDict(TypedDict):
    """Coverage state for each family on one target date."""

    date: str
    iso_week: str
    ordinal_week: str
    families: dict[str, str]


class TemporalSourceEvidenceDict(TypedDict):
    """Packet presence and ingestion evidence, with unknown time explicit."""

    family: str
    target_date: str
    source_created_at: str | None
    ingestion_date: str | None


class TemporalMissingSourceDict(TypedDict):
    """Expected family-day with no durable packet."""

    date: str
    family: str


class TemporalLateBackfillDict(TypedDict):
    """Packet whose ingestion date follows its target date."""

    date: str
    family: str
    created_date: str | None


class TemporalBoundaryPolicyDict(TypedDict):
    """Declared target, open-day, calendar and period boundaries."""

    target_date: str
    open_day: str
    iso_week: str
    ordinal_week: str
    calendar_exclusions: str
    complete: str


class TemporalCoveragePayloadDict(TypedDict):
    """Bounded coverage matrix and closeability evidence."""

    project: str
    timezone: str
    start_date: str
    end_date: str
    matrix: list[TemporalCoverageRowDict]
    closable_daily: list[str]
    open_daily: list[str]
    missing_expected_sources: list[TemporalMissingSourceDict]
    late_backfills: list[TemporalLateBackfillDict]
    weekly_close_due: bool
    monthly_close_due: bool
    unparsed_note_count: int
    boundary_policy: TemporalBoundaryPolicyDict
    source_evidence: list[TemporalSourceEvidenceDict]


@dataclass(frozen=True, slots=True)
class TemporalCoverageRow:
    """Computed family coverage for one target date."""

    date: str
    iso_week: str
    ordinal_week: str
    families: dict[str, TemporalCoverageState]


@dataclass(frozen=True, slots=True)
class TemporalSourceEvidence:
    """Packet target and observed ingestion time, including unknown time."""

    family: str
    target_date: str
    source_created_at: str | None
    ingestion_date: str | None


@dataclass(frozen=True, slots=True)
class TemporalMissingSource:
    """Expected family-day whose packet is absent."""

    date: str
    family: str


@dataclass(frozen=True, slots=True)
class TemporalLateBackfill:
    """A packet observed after its target date."""

    date: str
    family: str
    created_date: str | None


@dataclass(frozen=True, slots=True)
class TemporalBoundaryPolicy:
    """Explicit interpretation of coverage dates and completeness."""

    target_date: str
    open_day: str
    iso_week: str
    ordinal_week: str
    calendar_exclusions: str
    complete: str


@dataclass(frozen=True, slots=True)
class TemporalCoverageResult:
    """Completed coverage matrix and its source and closeability evidence."""

    project: str
    timezone: str
    start_date: str
    end_date: str
    matrix: list[TemporalCoverageRow]
    closable_daily: list[str]
    open_daily: list[str]
    missing_expected_sources: list[TemporalMissingSource]
    late_backfills: list[TemporalLateBackfill]
    weekly_close_due: bool
    monthly_close_due: bool
    unparsed_note_count: int
    boundary_policy: TemporalBoundaryPolicy
    source_evidence: list[TemporalSourceEvidence]

    def to_dict(self) -> TemporalCoveragePayloadDict:
        """Serialize coverage at the service response boundary.

        Returns:
            Ordered response fields with typed nested records and explicit nulls.
        """
        state_values = {state: state.value for state in TemporalCoverageState}
        return TemporalCoveragePayloadDict(
            project=self.project,
            timezone=self.timezone,
            start_date=self.start_date,
            end_date=self.end_date,
            matrix=[
                TemporalCoverageRowDict(
                    date=row.date,
                    iso_week=row.iso_week,
                    ordinal_week=row.ordinal_week,
                    families={
                        family: state_values[state]
                        for family, state in row.families.items()
                    },
                )
                for row in self.matrix
            ],
            closable_daily=self.closable_daily,
            open_daily=self.open_daily,
            missing_expected_sources=[
                TemporalMissingSourceDict(date=item.date, family=item.family)
                for item in self.missing_expected_sources
            ],
            late_backfills=[
                TemporalLateBackfillDict(
                    date=item.date, family=item.family, created_date=item.created_date
                )
                for item in self.late_backfills
            ],
            weekly_close_due=self.weekly_close_due,
            monthly_close_due=self.monthly_close_due,
            unparsed_note_count=self.unparsed_note_count,
            boundary_policy=TemporalBoundaryPolicyDict(
                target_date=self.boundary_policy.target_date,
                open_day=self.boundary_policy.open_day,
                iso_week=self.boundary_policy.iso_week,
                ordinal_week=self.boundary_policy.ordinal_week,
                calendar_exclusions=self.boundary_policy.calendar_exclusions,
                complete=self.boundary_policy.complete,
            ),
            source_evidence=[
                TemporalSourceEvidenceDict(
                    family=item.family,
                    target_date=item.target_date,
                    source_created_at=item.source_created_at,
                    ingestion_date=item.ingestion_date,
                )
                for item in self.source_evidence
            ],
        )
