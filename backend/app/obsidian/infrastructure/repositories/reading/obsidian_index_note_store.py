"""Read indexed notes and detect canonical duplicates."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianContextDuplicateQuery,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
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
from app.obsidian.infrastructure.repositories.obsidian_index_row_cleanup import (
    get_obsidian_file_by_path,
)


class ObsidianIndexNoteStore(IObsidianIndexNoteRepository):
    """Read indexed notes and detect canonical duplicates."""

    def __init__(self, session: AsyncSession) -> None:
        """Create the query store.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def get_by_id(self, note_id: str) -> ObsidianNote | None:
        """Read one indexed note by id.

        Args:
            note_id: Stable note id.

        Returns:
            Note entity when found.
        """
        model = await self._session.get(entity=ObsidianFileORM, ident=note_id)
        return None if model is None else note_from_model(model)

    async def get_by_ids(self, note_ids: tuple[str, ...]) -> tuple[ObsidianNote, ...]:
        """Read found indexed notes for one bounded set of stable ids.

        Args:
            note_ids: Bounded stable note ids supplied by the caller.

        Returns:
            Found notes in database-returned order.
        """
        if not note_ids:
            return ()
        rows = await self._session.scalars(
            select(ObsidianFileORM).where(ObsidianFileORM.note_id.in_(note_ids))
        )
        return tuple(note_from_model(model) for model in rows.all())

    async def get_by_path(self, relative_path: str) -> ObsidianNote | None:
        """Read one indexed note by vault-relative path.

        Args:
            relative_path: Vault-relative path.

        Returns:
            Note entity when found.
        """
        model = await get_obsidian_file_by_path(
            session=self._session, relative_path=relative_path
        )
        return None if model is None else note_from_model(model)

    async def find_context_duplicate(
        self,
        query: ObsidianContextDuplicateQuery,
    ) -> ObsidianNote | None:
        """Return an indexed Context with the same scope identity and body hash.

        Args:
            query: Canonical duplicate lookup constraints.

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
            func.upper(extract("scope")) == query.scope,
            extract("content_hash") == query.content_hash,
        )
        identity_filters = (
            ("project", query.project),
            ("workspace_id", query.workspace_id),
            ("agent_id", query.agent_id),
            ("user_id", query.user_id),
            ("session_id", query.session_id),
        )
        for field_name, field_value in identity_filters:
            column = extract(field_name)
            statement = statement.where(
                column.is_(None) if field_value is None else column == field_value
            )
        model = await self._session.scalar(statement.limit(1))
        return None if model is None else note_from_model(model)

    async def list_identity_candidates(
        self,
        project: str,
    ) -> tuple[ObsidianNote, ...] | None:
        """Return body-less indexed notes for a project when all rows are INDEXED.

        Args:
            project: Project name or slug to match case-insensitively.

        Returns:
            Indexed notes without body text, or None when non-INDEXED rows exist.
        """
        non_indexed = await self._session.scalar(
            select(ObsidianFileORM.note_id)
            .where(ObsidianFileORM.index_status != ObsidianIndexStatus.INDEXED.value)
            .limit(1)
        )
        if non_indexed is not None:
            return None

        normalized_project = " ".join(project.casefold().split())
        project_expr = func.lower(
            func.regexp_replace(
                func.btrim(
                    func.coalesce(
                        func.nullif(func.btrim(ObsidianFileORM.project), ""),
                        ObsidianFileORM.frontmatter_json.op("->>")("project"),
                        "",
                    )
                ),
                r"\s+",
                " ",
                "g",
            )
        )
        rows = await self._session.execute(
            select(
                ObsidianFileORM.note_id,
                ObsidianFileORM.relative_path,
                ObsidianFileORM.alexandria_type,
                ObsidianFileORM.title,
                ObsidianFileORM.status,
                ObsidianFileORM.tags,
                ObsidianFileORM.project,
                ObsidianFileORM.source,
                ObsidianFileORM.content_hash,
                ObsidianFileORM.source_hash,
                ObsidianFileORM.frontmatter_json,
                ObsidianFileORM.index_status,
                ObsidianFileORM.error_message,
                ObsidianFileORM.size_bytes,
                ObsidianFileORM.modified_at,
                ObsidianFileORM.indexed_at,
            )
            .where(project_expr == normalized_project)
            .order_by(ObsidianFileORM.relative_path, ObsidianFileORM.note_id)
        )
        return tuple(
            ObsidianNote(
                note_id=note_id,
                relative_path=relative_path,
                alexandria_type=AlexandriaNoteType(alexandria_type),
                title=title,
                status=status,
                tags=tuple(tags),
                project=note_project,
                source=source,
                content_hash=content_hash,
                frontmatter=frontmatter_json,
                body="",
                index_status=ObsidianIndexStatus(index_status),
                error_message=error_message,
                size_bytes=size_bytes,
                modified_at=modified_at,
                indexed_at=indexed_at,
                source_hash=source_hash,
            )
            for (
                note_id,
                relative_path,
                alexandria_type,
                title,
                status,
                tags,
                note_project,
                source,
                content_hash,
                source_hash,
                frontmatter_json,
                index_status,
                error_message,
                size_bytes,
                modified_at,
                indexed_at,
            ) in rows.all()
        )
