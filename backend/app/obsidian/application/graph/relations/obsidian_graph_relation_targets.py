"""Dynamic frontmatter target parsing for Obsidian graph relations."""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from app.obsidian.domain.event_enum.obsidian_enums import ObsidianRelationType
from app.shared.serialization.orjson_codec import loads_json


@dataclass(frozen=True, slots=True)
class _RelationTarget:
    """Immutable target extracted from a frontmatter relation value."""

    path: str | None
    note_id: str | None
    relation: ObsidianRelationType | None


def _relation_targets(
    value: object,
    field_name: str | None = None,
) -> Iterable[_RelationTarget]:
    if value is None:
        return ()
    if isinstance(value, str):
        sequence = _target_sequence_from_string(value)
        if sequence is not None:
            return tuple(
                target
                for item in sequence
                for target in _relation_targets(item, field_name=field_name)
            )
        parsed = _target_mapping_from_string(value)
        if parsed is not None:
            return (_target_from_mapping(parsed, field_name=field_name),)
        return (_RelationTarget(path=value, note_id=None, relation=None),)
    if isinstance(value, Mapping):
        return (_target_from_mapping(value, field_name=field_name),)
    if isinstance(value, Sequence):
        targets: list[_RelationTarget] = []
        for item in value:
            if isinstance(item, str):
                parsed = _target_mapping_from_string(item)
                if parsed is not None:
                    targets.append(_target_from_mapping(parsed, field_name=field_name))
                else:
                    targets.append(
                        _RelationTarget(path=item, note_id=None, relation=None)
                    )
            elif isinstance(item, Mapping):
                targets.append(_target_from_mapping(item, field_name=field_name))
        return targets
    return ()


def _target_mapping_from_string(value: str) -> Mapping[object, object] | None:
    """Execute target mapping from string.

    Returns:
        Mapping decoded from a serialized literal string, when present.
    """
    if not value.lstrip().startswith("{"):
        return None
    parsed = _structured_value(value)
    if not isinstance(parsed, Mapping):
        return None
    return parsed


def _target_sequence_from_string(value: str) -> Sequence[object] | None:
    """Execute target sequence from string.

    Returns:
        Sequence decoded from a serialized literal string, when present.
    """
    if not value.lstrip().startswith("["):
        return None
    parsed = _structured_value(value)
    if not isinstance(parsed, Sequence) or isinstance(parsed, str):
        return None
    return parsed


def _structured_value(value: str) -> object:
    """Parse JSON or a serialized Python literal for subsequent runtime narrowing.

    Returns:
        Literal result, including Python-repr metadata stored by existing vault notes, or None on parse failure.
    """
    try:
        return loads_json(value)
    except ValueError:
        try:
            return ast.literal_eval(value)
        except SyntaxError, ValueError:
            return None


def _target_from_mapping(
    value: Mapping[object, object],
    field_name: str | None,
) -> _RelationTarget:
    path = (
        _string_field(value, "path")
        or _string_field(value, "target_path")
        or (
            _string_field(value, "detail_path") if field_name == "source_refs" else None
        )
    )
    source_id = (
        _string_field(value, "source_id") if field_name == "source_refs" else None
    )
    note_id = (
        source_id
        or _string_field(value, "target_note_id")
        or _string_field(value, "id")
    )
    relation_value = _string_field(value, "relation")
    relation = _relation_or_none(relation_value)
    return _RelationTarget(path=path, note_id=note_id, relation=relation)


def _string_field(value: Mapping[object, object], key: str) -> str | None:
    raw = value.get(key)
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def _relation_or_none(value: str | None) -> ObsidianRelationType | None:
    if value is None:
        return None
    try:
        return ObsidianRelationType(value)
    except ValueError:
        return None
