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
            """Execute extract.

            Args:
                field_name: Field name used by this operation.

            Returns:
                ColumnElement[str] result produced by extract.
            """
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
