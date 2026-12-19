"""Normalize caller input into FTS tsquery text and file-level predicates."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from sqlalchemy import Text, bindparam, cast as sql_cast, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, array as pg_array
from sqlalchemy.sql.elements import ColumnElement

from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.shared.utils.text_metrics import extract_word_tokens

MAX_FTS_TOKEN_COUNT = 32
MAX_FTS_TOKEN_LENGTH = 64
# Prefix-matching these expands to huge GIN posting lists ("to:*", "and:*") and
# dominated long natural-language queries (46 of 56 ms measured 2026-12-19), so
# they match exactly instead.
# fmt: off
EXACT_MATCH_FTS_TOKENS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for", "from",
    "how", "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "was",
    "what", "when", "where", "which", "who", "why", "with",
})
# fmt: on

type ObsidianFtsParameter = str | int | list[str]


def normalized_tsquery_text(query_text: str) -> str | None:
    """Tokenize one raw query into an AND tsquery, prefix-matching content tokens."""
    tokens = extract_word_tokens(
        query_text.strip(),
        max_tokens=MAX_FTS_TOKEN_COUNT,
        max_token_length=MAX_FTS_TOKEN_LENGTH,
    )
    return (
        " & ".join(
            token if token.lower() in EXACT_MATCH_FTS_TOKENS else f"{token}:*"
            for token in tokens
        )
        if tokens
        else None
    )


def build_file_conditions(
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
    conds: list[ColumnElement[bool]] = [
        ObsidianFileORM.index_status == bindparam("indexed_status")
    ]
    if alexandria_type is not None:
        conds.append(ObsidianFileORM.alexandria_type == bindparam("alexandria_type"))
        parameters["alexandria_type"] = alexandria_type.value
    if excluded_alexandria_types:
        param = bindparam("excluded_alexandria_types", expanding=True)
        conds.append(ObsidianFileORM.alexandria_type.not_in(param))
        parameters["excluded_alexandria_types"] = [
            t.value for t in excluded_alexandria_types
        ]
    if excluded_statuses:
        param = bindparam("excluded_statuses", expanding=True)
        conds.append(func.lower(ObsidianFileORM.status).not_in(param))
        parameters["excluded_statuses"] = [s.strip().lower() for s in excluded_statuses]
    if included_statuses:
        param = bindparam("included_statuses", expanding=True)
        conds.append(ObsidianFileORM.recall_status.in_(param))
        parameters["included_statuses"] = [s.strip().lower() for s in included_statuses]
    if excluded_path_prefixes:
        for index, prefix in enumerate(excluded_path_prefixes):
            name = f"excluded_path_prefix_{index}"
            conds.append(
                ~ObsidianFileORM.relative_path.like(bindparam(name), escape="\\")
            )
            parameters[name] = f"{_escape_like_pattern(prefix)}%"
    if project is not None:
        conds.append(ObsidianFileORM.project == bindparam("project"))
        parameters["project"] = project
    if tags:
        tags_jsonb = sql_cast(ObsidianFileORM.tags, JSONB)
        for index, tag in enumerate(tags):
            name = f"required_tag_{index}"
            conds.append(tags_jsonb.contains(bindparam(name, type_=JSONB)))
            parameters[name] = [tag]
    if extra_file_predicate is not None:
        conds.append(extra_file_predicate)
    return conds


def _escape_like_pattern(value: str) -> str:
    """Escape SQL LIKE wildcards in a literal path prefix."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def exact_alias_match() -> ColumnElement[bool]:
    """Return an indexable exact match over scalar or array alias frontmatter."""
    alias_array = sql_cast(
        pg_array([bindparam("exact_alias", type_=Text)]), ARRAY(Text)
    )
    expr = func.obsidian_normalized_aliases(ObsidianFileORM.frontmatter_json).op("@>")(
        alias_array
    )
    return cast(ColumnElement[bool], expr)


def normalized_alias(value: str) -> str:
    """Normalize one alias lookup using canonical whitespace and case rules."""
    return " ".join(value.casefold().split())
