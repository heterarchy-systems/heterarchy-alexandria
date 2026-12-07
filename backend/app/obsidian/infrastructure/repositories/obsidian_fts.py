"""PostgreSQL full-text helpers for Obsidian vault search."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import cast

from sqlalchemy import (
    Select,
    Text,
    bindparam,
    case,
    cast as sql_cast,
    func,
    literal_column,
    or_,
    select,
    union,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, array as pg_array
from sqlalchemy.sql.elements import ColumnElement

from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.shared.utils.text_metrics import extract_word_tokens

MAX_FTS_TOKEN_COUNT = 32
MAX_FTS_TOKEN_LENGTH = 64
EXACT_TITLE_FTS_RANK_BOOST = 1.0
EXACT_ALIAS_FTS_RANK_BOOST = 1.0

type ObsidianFtsRow = tuple[str, str, float]
type ObsidianFtsStatement = Select[ObsidianFtsRow]
type ObsidianFtsParameter = str | int | list[str]


@dataclass(slots=True)
class ObsidianFtsQuery:
    """SQL statement and parameters for one Obsidian PostgreSQL FTS query."""

    statement: ObsidianFtsStatement
    parameters: Mapping[str, ObsidianFtsParameter]

    def __post_init__(self) -> None:
        """Freeze SQL bind parameters after query construction."""
        self.parameters = MappingProxyType(dict(self.parameters))


def build_obsidian_fts_query(
    query_text: str,
    limit: int,
    alexandria_type: AlexandriaNoteType | None = None,
    excluded_alexandria_types: Sequence[AlexandriaNoteType] | None = None,
    excluded_statuses: list[str] | None = None,
    included_statuses: list[str] | None = None,
    excluded_path_prefixes: list[str] | None = None,
    project: str | None = None,
    tags: Sequence[str] | None = None,
    *,
    extra_file_predicate: ColumnElement[bool] | None = None,
    original_query_text: str | None = None,
) -> ObsidianFtsQuery | None:
    """Build a bound PostgreSQL full-text query from validated search input.

    Args:
        query_text: User search text.
        limit: Maximum number of ranked chunk matches.
        alexandria_type: Optional note type filter.
        excluded_alexandria_types: Note types to exclude.
        excluded_statuses: Note statuses to exclude.
        included_statuses: Note statuses to include.
        excluded_path_prefixes: Vault path prefixes to exclude.
        project: Optional project filter.
        tags: Optional required tags.
        extra_file_predicate: Optional additional filter over ``obsidian_files``
            pushed into candidate selection and note scoring.
        original_query_text: Optional unreduced user query text used for exact
            title and alias boost matching instead of a reduced query variant.

    Returns:
        Bound PostgreSQL FTS query, or None when no searchable tokens remain.
    """
    tokens = extract_word_tokens(
        query_text.strip(),
        max_tokens=MAX_FTS_TOKEN_COUNT,
        max_token_length=MAX_FTS_TOKEN_LENGTH,
    )
    if not tokens:
        return None
    normalized = " & ".join(f"{token}:*" for token in tokens)
    config = literal_column("'simple'")
    query = func.to_tsquery(config, bindparam("query"))
    exact_query_text = (
        original_query_text if original_query_text is not None else query_text
    )
    parameters: dict[str, ObsidianFtsParameter] = {
        "query": normalized,
        "exact_title": exact_query_text.strip().lower(),
        "exact_alias": _normalized_alias(exact_query_text),
        "limit": limit,
        "indexed_status": "indexed",
    }
    file_conditions = _build_file_conditions(
        parameters=parameters,
        alexandria_type=alexandria_type,
        excluded_alexandria_types=excluded_alexandria_types,
        excluded_statuses=excluded_statuses,
        included_statuses=included_statuses,
        excluded_path_prefixes=excluded_path_prefixes,
        project=project,
        tags=tags,
        extra_file_predicate=extra_file_predicate,
    )
    exact_title_boost = case(
        (
            func.lower(func.trim(ObsidianFileORM.title)) == bindparam("exact_title"),
            EXACT_TITLE_FTS_RANK_BOOST,
        ),
        else_=0.0,
    )
    alias_notes = (
        select(ObsidianFileORM.note_id)
        .where(_exact_alias_match(), *file_conditions)
        .cte("obsidian_fts_alias_notes")
        .prefix_with("MATERIALIZED")
    )
    chunk_matches = (
        select(
            ObsidianChunkORM.id.label("chunk_id"),
            ObsidianChunkORM.note_id.label("note_id"),
            func.ts_rank_cd(ObsidianChunkORM.search_document, query).label(
                "chunk_rank"
            ),
        )
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .where(ObsidianChunkORM.search_document.op("@@")(query), *file_conditions)
        .cte("obsidian_fts_chunk_matches")
        .prefix_with("MATERIALIZED")
    )
    candidate_notes = union(
        select(ObsidianFileORM.note_id).where(
            ObsidianFileORM.search_document.op("@@")(query),
            *file_conditions,
        ),
        select(alias_notes.c.note_id),
        select(chunk_matches.c.note_id),
    ).subquery("obsidian_fts_candidate_notes")
    exact_alias_boost = case(
        (alias_notes.c.note_id.is_not(None), EXACT_ALIAS_FTS_RANK_BOOST),
        else_=0.0,
    )
    note_rank = (func.ts_rank_cd(ObsidianFileORM.search_document, query) * 0.5).label(
        "note_rank"
    )
    include_all_chunks = or_(
        ObsidianFileORM.search_document.op("@@")(query),
        alias_notes.c.note_id.is_not(None),
    ).label("include_all_chunks")
    # Stored file tsvectors and alias boosts are scored once per eligible candidate note.
    note_scores = (
        select(
            ObsidianFileORM.note_id,
            note_rank,
            exact_title_boost.label("title_boost"),
            exact_alias_boost.label("alias_boost"),
            include_all_chunks,
        )
        .join(candidate_notes, candidate_notes.c.note_id == ObsidianFileORM.note_id)
        .outerjoin(alias_notes, alias_notes.c.note_id == ObsidianFileORM.note_id)
        .where(*file_conditions)
        .cte("obsidian_fts_note_scores")
        .prefix_with("MATERIALIZED")
    )
    zero_chunk_rank = literal_column("0.0::real")
    rank = cast(
        ColumnElement[float],
        (
            func.coalesce(chunk_matches.c.chunk_rank, zero_chunk_rank)
            + note_scores.c.note_rank
            + note_scores.c.title_boost
            + note_scores.c.alias_boost
        ).label("rank"),
    )
    # Keep obsidian_files joined so outer callers may still append file predicates.
    ranked_chunks = (
        select(ObsidianChunkORM.id, ObsidianChunkORM.note_id, rank)
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .join(note_scores, note_scores.c.note_id == ObsidianChunkORM.note_id)
        .outerjoin(chunk_matches, chunk_matches.c.chunk_id == ObsidianChunkORM.id)
        .where(
            or_(
                note_scores.c.include_all_chunks.is_(True),
                chunk_matches.c.chunk_id.is_not(None),
            )
        )
        .order_by(rank.desc())
        .limit(bindparam("limit"))
    )
    return ObsidianFtsQuery(
        statement=ranked_chunks,
        parameters=parameters,
    )


def _build_file_conditions(
    *,
    parameters: dict[str, ObsidianFtsParameter],
    alexandria_type: AlexandriaNoteType | None,
    excluded_alexandria_types: Sequence[AlexandriaNoteType] | None,
    excluded_statuses: list[str] | None,
    included_statuses: list[str] | None,
    excluded_path_prefixes: list[str] | None,
    project: str | None,
    tags: Sequence[str] | None,
    extra_file_predicate: ColumnElement[bool] | None,
) -> list[ColumnElement[bool]]:
    """Build reusable file-level predicates and bind parameter values."""
    conditions: list[ColumnElement[bool]] = [
        ObsidianFileORM.index_status == bindparam("indexed_status")
    ]
    if alexandria_type is not None:
        conditions.append(
            ObsidianFileORM.alexandria_type == bindparam("alexandria_type")
        )
        parameters["alexandria_type"] = alexandria_type.value
    if excluded_alexandria_types:
        conditions.append(
            ObsidianFileORM.alexandria_type.not_in(
                bindparam("excluded_alexandria_types", expanding=True)
            )
        )
        parameters["excluded_alexandria_types"] = [
            note_type.value for note_type in excluded_alexandria_types
        ]
    if excluded_statuses:
        conditions.append(
            func.lower(ObsidianFileORM.status).not_in(
                bindparam("excluded_statuses", expanding=True)
            )
        )
        parameters["excluded_statuses"] = [
            status.strip().lower() for status in excluded_statuses
        ]
    if included_statuses:
        conditions.append(
            ObsidianFileORM.recall_status.in_(
                bindparam("included_statuses", expanding=True)
            )
        )
        parameters["included_statuses"] = [
            status.strip().lower() for status in included_statuses
        ]
    if excluded_path_prefixes:
        for index, prefix in enumerate(excluded_path_prefixes):
            parameter_name = f"excluded_path_prefix_{index}"
            conditions.append(
                ~ObsidianFileORM.relative_path.like(
                    bindparam(parameter_name),
                    escape="\\",
                )
            )
            parameters[parameter_name] = f"{_escape_like_pattern(prefix)}%"
    if project is not None:
        conditions.append(ObsidianFileORM.project == bindparam("project"))
        parameters["project"] = project
    if tags:
        tags_jsonb = sql_cast(ObsidianFileORM.tags, JSONB)
        for index, tag in enumerate(tags):
            parameter_name = f"required_tag_{index}"
            conditions.append(
                tags_jsonb.contains(bindparam(parameter_name, type_=JSONB))
            )
            parameters[parameter_name] = [tag]
    if extra_file_predicate is not None:
        conditions.append(extra_file_predicate)
    return conditions


def _escape_like_pattern(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _exact_alias_match() -> ColumnElement[bool]:
    """Return an indexable exact match over scalar or array alias frontmatter."""
    alias_array = sql_cast(
        pg_array([bindparam("exact_alias", type_=Text)]),
        ARRAY(Text),
    )
    return cast(
        ColumnElement[bool],
        func.obsidian_normalized_aliases(ObsidianFileORM.frontmatter_json).op("@>")(
            alias_array
        ),
    )


def _normalized_alias(value: str) -> str:
    """Normalize one alias lookup using canonical whitespace and case rules."""
    return " ".join(value.casefold().split())
