"""Frontmatter metadata type-integrity regression tests."""

from __future__ import annotations

import pytest

from app.obsidian.infrastructure.markdown.frontmatter import (
    frontmatter_json,
    parse_markdown_document,
    render_markdown_document,
)
from app.shared.type_validation.frontmatter_metadata_normalization import (
    normalize_boolean_metadata,
    normalize_string_collection,
)
from app.shared.types.extra_types import JSONValue


@pytest.mark.parametrize(
    "value",
    [
        [["nested"]],
        {"alpha": "beta"},
        1,
        ("alpha", 2),
        "('alpha', 'beta')",
        ["('alpha', 'beta')"],
        "()",
        "{'alpha': 'beta'}",
        '["alpha", "beta"]',
        "[['nested']]",
        "set(['alpha'])",
    ],
)
def test_string_collection_normalization_rejects_unsafe_or_invalid_shapes(
    value: JSONValue,
) -> None:
    with pytest.raises(ValueError, match="string collection"):
        normalize_string_collection(value)


@pytest.mark.parametrize(
    "value",
    [
        "true",
        "false",
        " TRUE ",
        "yes",
        "no",
        "1",
        "0",
        "on",
        "off",
        "truthy",
        1,
        0,
        None,
    ],
)
def test_boolean_metadata_normalization_rejects_non_boolean_values(
    value: JSONValue,
) -> None:
    with pytest.raises(ValueError, match="boolean metadata"):
        normalize_boolean_metadata(value)


def test_frontmatter_render_parse_preserves_collection_and_scalar_types() -> None:
    rendered = render_markdown_document(
        {
            "tags": ("Evidence Intelligence", "2026-07-29"),
            "artifact_refs": [],
            "source_of_truth": True,
            "reviewed": False,
            "confidence": None,
            "priority": 3,
            "ratio": 0.5,
            "boolean_like_text": "true",
            "numeric_text": "3",
        },
        "# Body",
    )

    assert "tags:\n  - Evidence Intelligence\n  - 2026-07-29" in rendered
    assert "artifact_refs: []" in rendered
    assert "source_of_truth: true" in rendered
    assert "reviewed: false" in rendered
    assert "confidence: null" in rendered

    parsed = frontmatter_json(parse_markdown_document(rendered).frontmatter)
    assert parsed == {
        "tags": ["Evidence Intelligence", "2026-07-29"],
        "artifact_refs": [],
        "source_of_truth": True,
        "reviewed": False,
        "confidence": None,
        "priority": 3,
        "ratio": 0.5,
        "boolean_like_text": "true",
        "numeric_text": "3",
    }
