"""Read indexed notes and detect canonical duplicates."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer
from sqlalchemy.sql.elements import ColumnElement

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianContextDuplicateQuery,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ContextPublicationField,
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_note_repository import (
    IObsidianIndexNoteRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    note_from_model,
)


class ObsidianIndexNoteStore(IObsidianIndexNoteRepository):
    """Read indexed notes and detect canonical duplicates."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(
        self, note_id: str, *, include_body: bool = True
    ) -> ObsidianNote | None:
        """Only fetch the stored body if it will be used."""
        return await self._one(ObsidianFileORM.note_id == note_id, include_body)

    async def get_by_path(
        self, relative_path: str, *, include_body: bool = True
    ) -> ObsidianNote | None:
        """Read by unique path, allowing metadata-only canonical reloads."""
        return await self._one(
            ObsidianFileORM.relative_path == relative_path, include_body
        )

    async def _one(
        self, condition: ColumnElement[bool], include_body: bool
    ) -> ObsidianNote | None:
        query = select(ObsidianFileORM).where(condition)
        if not include_body:
            query = query.options(defer(ObsidianFileORM.body, raiseload=True))
        model = await self._session.scalar(query)
        return (
            note_from_model(model, include_body=include_body)
            if model is not None
            else None
        )

    async def get_by_ids(
        self, note_ids: tuple[str, ...], include_body: bool = True
    ) -> tuple[ObsidianNote, ...]:
        """Read found indexed notes for one bounded set of stable ids."""
        if not note_ids:
            return ()
        statement = select(ObsidianFileORM).where(ObsidianFileORM.note_id.in_(note_ids))
        if not include_body:
            statement = statement.options(defer(ObsidianFileORM.body, raiseload=True))
        rows = await self._session.scalars(statement)
        return tuple(
            note_from_model(model, include_body=include_body) for model in rows.all()
        )

    async def find_context_duplicate(
        self,
        query: ObsidianContextDuplicateQuery,
    ) -> ObsidianNote | None:
        """Return an indexed Context with the same scope identity and body hash.

        Returns:
            Existing duplicate Context when found.
        """
        frontmatter = ObsidianFileORM.frontmatter_json

        def extract(field_name: str) -> ColumnElement[str]:
            return func.json_extract_path_text(frontmatter, field_name)

        statement = select(ObsidianFileORM).where(
            ObsidianFileORM.note_id != query.excluded_note_id,
            ObsidianFileORM.alexandria_type == "context",
            ObsidianFileORM.index_status == ObsidianIndexStatus.INDEXED.value,
            ObsidianFileORM.recall_scope == query.scope,
            ObsidianFileORM.content_hash == query.content_hash,
            ObsidianFileORM.recall_project == query.project,
            ObsidianFileORM.recall_workspace_id == query.workspace_id,
            ObsidianFileORM.recall_agent_id == query.agent_id,
            ObsidianFileORM.recall_user_id == query.user_id,
            ObsidianFileORM.recall_session_id == query.session_id,
            func.coalesce(extract("visibility"), ObsidianFileORM.recall_scope)
            == query.visibility,
        )
        for field_name, field_value in zip(
            ContextPublicationField, query.publication, strict=True
        ):
            column = extract(field_name)
            statement = statement.where(
                column.is_(None) if field_value is None else column == field_value
            )
        model = await self._session.scalar(statement.limit(1))
        return None if model is None else note_from_model(model)

    async def list_identity_candidates(
        self, project: str, entity: str
    ) -> tuple[ObsidianNote, ...] | None:
        """Read a conservative subset for the canonical Python identity check."""
        file = ObsidianFileORM
        incomplete = await self._session.scalar(
            select(file.note_id)
            .where(file.index_status != ObsidianIndexStatus.INDEXED.value)
            .limit(1)
        )
        if incomplete is not None:
            return None
        indexed_project = func.coalesce(
            func.nullif(func.btrim(file.project), ""),
            file.frontmatter_json["project"].as_string(),
            "",
        )
        rows = await self._session.scalars(
            select(file)
            .options(defer(file.body, raiseload=True))
            .where(
                _may_match(indexed_project, project),
                _may_match(file.frontmatter_json["entity"].as_string(), entity),
            )
            .order_by(file.relative_path, file.note_id)
        )
        return tuple(note_from_model(model, include_body=False) for model in rows)


def _may_match(column: ColumnElement[str], value: str) -> ColumnElement[bool]:
    """PostgreSQL lower() is not Unicode casefold. Recheck non-ASCII candidates in Python."""
    normalized = func.lower(func.btrim(func.regexp_replace(column, r"\s+", " ", "g")))
    return (normalized == " ".join(value.casefold().split())) | (
        func.octet_length(column) != func.char_length(column)
    )
