"""Structured Obsidian index failure persistence store."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import batched
from typing import NotRequired

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import TypedDict

from app.obsidian.domain.entities.obsidian_note import (
    ObsidianIndexError,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexErrorCode,
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_error_repository import (
    IObsidianIndexErrorRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    displaced_revision,
    note_from_model,
)
from app.obsidian.infrastructure.repositories.obsidian_index_row_cleanup import (
    discard_obsidian_note_index,
    get_obsidian_file_by_path,
)
from app.shared.compute.native_text_hashing import hash_text
from app.shared.types.extra_types import JSONValue
from app.shared.types.types_convert_utils import aware_utc_datetime


class IndexErrorFrontmatterDict(TypedDict, closed=True):
    """Known metadata fields stored for an index-error projection row."""

    index_error_code: str
    id: NotRequired[str]


@dataclass(frozen=True, slots=True)
class IndexErrorFrontmatter:
    """Index error identity recorded without inventing an absent Context id."""

    error_code: ObsidianIndexErrorCode
    context_id: str | None

    def to_dict(self) -> IndexErrorFrontmatterDict:
        """Serialize diagnostic metadata with the original optional id shape.

        Returns:
            Error code and an id only when the source supplies one.
        """
        if self.context_id is None:
            return IndexErrorFrontmatterDict(index_error_code=self.error_code.value)
        return IndexErrorFrontmatterDict(
            index_error_code=self.error_code.value,
            id=self.context_id,
        )


class ObsidianIndexErrorStore(IObsidianIndexErrorRepository):
    """Record and read structured note indexing failures."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record_index_error(self, error: ObsidianIndexError) -> None:
        """Persist a failed note row so operators can observe and recover it.

        Args:
            error: Structured note indexing failure.
        """
        path_model = await get_obsidian_file_by_path(
            session=self._session, relative_path=error.note_path
        )
        note_id = f"index-error:{hash_text(error.note_path)[:32]}"
        model = path_model
        if path_model is not None:
            await self._session.refresh(path_model, with_for_update=True)
            if path_model.revision_seen_at is not None:
                # Keep the FK parent on a transient failure. A real removal still cascades.
                prior = note_from_model(path_model)
                revision = await displaced_revision(
                    prior=prior, replaced_at=error.detected_at
                )
                if revision is not None:
                    self._session.add(revision)

            await discard_obsidian_note_index(
                session=self._session, note_id=path_model.note_id
            )
        if model is None:
            model = ObsidianFileORM(note_id=note_id)
            self._session.add(model)
        model.relative_path = error.note_path
        model.alexandria_type = "context"
        model.title = error.note_path.rsplit("/", maxsplit=1)[-1].removesuffix(".md")
        model.status = "error"
        model.tags = []
        model.project = None
        model.source = "reindex"
        model.content_hash = hash_text(error.note_path)
        model.frontmatter_json = dict[str, JSONValue](
            **IndexErrorFrontmatter(
                error_code=error.error_code,
                context_id=error.context_id,
            ).to_dict()
        )
        model.body = ""
        model.source_hash = None
        model.revision_seen_at = None
        model.index_status = ObsidianIndexStatus.ERROR.value
        model.error_message = error.error_message
        model.size_bytes = 0
        model.modified_at = error.detected_at
        model.indexed_at = error.detected_at
        await self._session.flush()

    async def clear_index_errors(self, note_paths: tuple[str, ...]) -> None:
        """Remove resolved failed-note rows without touching indexed content."""
        for paths in batched(note_paths, 1000, strict=False):
            models = await self._session.scalars(
                select(ObsidianFileORM).where(
                    ObsidianFileORM.index_status == ObsidianIndexStatus.ERROR.value,
                    ObsidianFileORM.relative_path.in_(paths),
                )
            )
            for model in models.all():
                await discard_obsidian_note_index(
                    session=self._session, note_id=model.note_id
                )
                await self._session.delete(model)
        await self._session.flush()

    async def list_index_errors(
        self,
        limit: int = 20,
    ) -> list[ObsidianIndexError]:
        """Return recent failed-note rows as structured diagnostics."""
        rows = await self._session.scalars(
            select(ObsidianFileORM)
            .where(ObsidianFileORM.index_status == ObsidianIndexStatus.ERROR.value)
            .order_by(ObsidianFileORM.indexed_at.desc())
            .limit(limit)
        )
        return [_index_error_from_model(model) for model in rows.all()]


def _index_error_from_model(model: ObsidianFileORM) -> ObsidianIndexError:
    error_text = model.error_message or "Unknown index error"
    stored_error_code = model.frontmatter_json.get("index_error_code")
    try:
        error_code = ObsidianIndexErrorCode(stored_error_code)
    except ValueError:
        error_code = ObsidianIndexErrorCode.INDEX_WRITE_FAILED
    stored_context_id = model.frontmatter_json.get("id")
    if isinstance(stored_context_id, str):
        context_id = stored_context_id
    elif model.note_id.startswith("index-error:"):
        context_id = None
    else:
        context_id = model.note_id
    return ObsidianIndexError(
        note_path=model.relative_path,
        context_id=context_id,
        error_code=error_code,
        error_message=error_text.strip(),
        detected_at=aware_utc_datetime(model.indexed_at),
    )
