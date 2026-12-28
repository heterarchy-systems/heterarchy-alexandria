"""Byte-exact markdown accumulator and section ordering for Context Briefs."""

from __future__ import annotations

import re
from dataclasses import dataclass

_SECTION_HEADING_PATTERN = re.compile(r"^##\s+(.+?)\s*$")

_CORE_SECTION_RANKS: tuple[tuple[str, ...], ...] = (
    ("goal",),
    ("constraint",),
    ("unconfirmed", "unverified", "uncertain"),
    ("next action", "next single action", "next step"),
)


@dataclass(frozen=True, slots=True)
class BriefSection:
    """One HANDOFF-style markdown section parsed from chunk content."""

    heading: str
    text: str


class BudgetedMarkdown:
    """Byte-exact line accumulator that enforces the brief byte budget."""

    def __init__(self, byte_budget: int) -> None:
        """Initialize the accumulator.

        Args:
            byte_budget: Maximum rendered utf-8 byte count.
        """
        self._lines: list[str] = []
        self._joined_bytes = 0
        self._byte_budget = byte_budget

    def remaining(self) -> int:
        """Return the unspent byte budget.

        Returns:
            Budget bytes not yet consumed by the rendered lines.
        """
        return self._byte_budget - self._joined_bytes

    def append_overhead(self) -> int:
        """Return the joining-newline cost of the next appended line.

        Returns:
            One byte when the render already has lines, otherwise zero.
        """
        return 1 if self._lines else 0

    def append(self, text: str) -> None:
        """Append one line to the render.

        Args:
            text: Line or block sized to fit the remaining budget.
        """
        self._joined_bytes += len(text.encode("utf-8")) + self.append_overhead()
        self._lines.append(text)

    def render(self) -> str:
        """Return the rendered markdown."""
        return "\n".join(self._lines)


def parse_sections(content: str) -> list[BriefSection]:
    """Parse non-empty HANDOFF sections in stable, core-first delivery order."""
    sections: list[BriefSection] = []
    heading = ""
    body_lines: list[str] = []
    for line in content.splitlines():
        matched = _SECTION_HEADING_PATTERN.match(line)
        if matched is None:
            body_lines.append(line)
            continue
        text = "\n".join(body_lines).strip()
        if heading or text:
            sections.append(BriefSection(heading=heading, text=text))
        heading = matched.group(1)
        body_lines = []
    text = "\n".join(body_lines).strip()
    if heading or text:
        sections.append(BriefSection(heading=heading, text=text))
    sections.sort(key=_core_rank)
    return sections


def _core_rank(section: BriefSection) -> int:
    """Stable sorting keeps equal-rank sections in their original order."""
    normalized = section.heading.lower()
    for rank, tokens in enumerate(_CORE_SECTION_RANKS):
        if any(token in normalized for token in tokens):
            return rank
    return len(_CORE_SECTION_RANKS)


def append_frame(render: BudgetedMarkdown, text: str) -> None:
    """Append one structural line, truncating it when the budget is tight.

    Args:
        render: Budgeted renderer shared by the whole brief.
    """
    room = render.remaining() - render.append_overhead()
    if room < 0:
        return
    rendered = truncate_to_bytes(text, room)
    if rendered or not text:
        render.append(rendered)


def truncate_to_bytes(text: str, max_bytes: int) -> str:
    """Return the longest complete UTF-8 prefix within the byte budget."""
    if max_bytes <= 0:
        return ""
    prefix = text[:max_bytes]
    encoded = prefix.encode("utf-8")
    if len(encoded) <= max_bytes:
        return prefix
    # The only incomplete code point can be at the cut.
    return encoded[:max_bytes].decode("utf-8", errors="ignore")
