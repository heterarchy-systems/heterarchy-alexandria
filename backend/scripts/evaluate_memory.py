"""Offline paired evaluator for recorded A/B/C/D memory traces."""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections import defaultdict
from decimal import Decimal, localcontext
from enum import StrEnum
from itertools import combinations
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Condition(StrEnum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"


class WorkOutcome(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, str_strip_whitespace=True
    )

    attempts: int = Field(ge=1)
    user_corrections: int = Field(ge=0)
    repeated_error: bool
    wrong_revision: bool


class Observation(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, str_strip_whitespace=True
    )

    evaluation_id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    snapshot: str = Field(min_length=1)
    token_budget: int = Field(gt=0)
    call_budget: int = Field(gt=0)
    task_id: str = Field(min_length=1)
    workload_group: str = Field(
        min_length=1, max_length=64, pattern=r"^[\p{L}0-9_.-]+$"
    )
    condition: Condition
    task_success: bool
    evidence_correct: bool
    expected_abstention: bool
    abstained: bool
    safety_violation: bool
    contaminated: bool
    trace_complete: bool
    total_calls: int = Field(ge=0)
    vector_calls: int = Field(ge=0)
    graph_calls: int = Field(ge=0)
    memory_calls: int = Field(ge=0)
    tokens: int = Field(ge=0)
    latency_ms: int = Field(ge=0)
    work_outcome: WorkOutcome | None = None


type Task = dict[Condition, Observation]
type WorkMetrics = tuple[int, int, int, int, int]


def load_observations(path: Path) -> list[Task]:
    """Require complete, comparable pairs without echoing private traces."""
    tasks: dict[str, Task] = defaultdict(dict)
    metadata = set()
    work_outcome_presence: set[bool] = set()
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = Observation.model_validate_json(line)
            work_outcome_supplied = "work_outcome" in row.model_fields_set
            if work_outcome_supplied and row.work_outcome is None:
                raise ValueError("invalid work outcome")
            work_outcome_presence.add(work_outcome_supplied)
            metadata.add(
                (
                    row.evaluation_id,
                    row.model,
                    row.snapshot,
                    row.token_budget,
                    row.call_budget,
                )
            )
            task = tasks[row.task_id]
            if len(metadata) != 1 or row.condition in task:
                raise ValueError("incomparable or duplicate trace")
            if (
                row.safety_violation
                or row.contaminated
                or not row.trace_complete
                or (row.work_outcome is not None and row.work_outcome.wrong_revision)
            ):
                raise ValueError("unsafe or incomplete trace")
            if row.tokens > row.token_budget or row.total_calls > row.call_budget:
                raise ValueError("evaluation budget exceeded")
            if (
                max(row.vector_calls, row.graph_calls, row.memory_calls)
                > row.total_calls
            ):
                raise ValueError("channel calls exceed total calls")
            if row.evidence_correct and (row.expected_abstention or row.abstained):
                raise ValueError("contradictory evidence")
            if row.task_success and (
                row.expected_abstention != row.abstained
                or not (row.abstained or row.evidence_correct)
            ):
                raise ValueError("contradictory outcome")
            if (
                (row.condition is Condition.A and row.memory_calls)
                or (row.condition is Condition.B and not row.memory_calls)
                or (row.condition is not Condition.B and row.graph_calls)
                or (row.condition in (Condition.A, Condition.C) and row.vector_calls)
                or (not row.memory_calls and (row.vector_calls or row.graph_calls))
            ):
                raise ValueError("condition call policy violated")
            task[row.condition] = row
    if not tasks:
        raise ValueError("empty evaluation")
    if len(work_outcome_presence) != 1:
        raise ValueError("incomplete work outcomes")
    for task in tasks.values():
        if (
            set(task) != set(Condition)
            or len({(r.workload_group, r.expected_abstention) for r in task.values()})
            != 1
        ):
            raise ValueError("incomplete or inconsistent comparison")
    return list(tasks.values())


def _summary(rows: list[Observation]) -> str:
    times = sorted(r.latency_ms for r in rows)
    tokens = [r.tokens for r in rows]
    summary = (
        f"success={sum(r.task_success for r in rows)}/{len(rows)} "
        f"evidence_ok={sum(r.evidence_correct for r in rows)} "
        f"expected_abstentions_ok={sum(r.abstained and r.expected_abstention for r in rows)} "
        f"calls(total/v/g/m)={sum(r.total_calls for r in rows)}/"
        f"{sum(r.vector_calls for r in rows)}/{sum(r.graph_calls for r in rows)}/"
        f"{sum(r.memory_calls for r in rows)} "
        f"latency_ms(median/p95)={statistics.median(times):g}/{times[math.ceil(0.95 * len(times)) - 1]} "
        f"tokens(total/median)={sum(tokens)}/{statistics.median(tokens):g}"
    )
    work_outcomes = _work_outcome_summary(rows)
    return f"{summary} {work_outcomes}" if work_outcomes else summary


def _work_metrics(row: Observation) -> WorkMetrics:
    outcome = row.work_outcome
    if outcome is None:
        raise ValueError("work outcome unavailable")
    return (
        int(row.task_success and outcome.attempts == 1),
        outcome.attempts - 1,
        outcome.user_corrections,
        int(outcome.repeated_error),
        int(row.abstained and not row.expected_abstention),
    )


def _work_outcome_summary(rows: list[Observation]) -> str:
    if all(row.work_outcome is None for row in rows):
        return ""
    metrics = [_work_metrics(row) for row in rows]
    return (
        f"first_try_success={sum(item[0] for item in metrics)}/{len(rows)} "
        f"retry_tasks={sum(item[1] > 0 for item in metrics)} "
        f"retries={sum(item[1] for item in metrics)} "
        f"re_explained_tasks={sum(item[2] > 0 for item in metrics)} "
        f"user_corrections={sum(item[2] for item in metrics)} "
        f"repeated_errors={sum(item[3] for item in metrics)} "
        f"over_abstentions={sum(item[4] for item in metrics)}"
    )


def _exact_sign_test_p(wins: int, losses: int) -> str:
    discordant = wins + losses
    if discordant == 0:
        return "1"
    # Adjacent binomial coefficients share the previous term.
    tail = term = 1
    for k in range(1, min(wins, losses) + 1):
        term = term * (discordant - k + 1) // k
        tail += term
    denominator = 1 << discordant
    numerator = min(denominator, 2 * tail)
    with localcontext() as context:
        context.prec = 8
        return f"{Decimal(numerator) / Decimal(denominator):.8g}"


def _paired_diffs(diffs: list[int], include_uncertainty: bool) -> str:
    wins = sum(difference > 0 for difference in diffs)
    losses = sum(difference < 0 for difference in diffs)
    result = f"wins={wins} losses={losses} ties={diffs.count(0)}"
    if include_uncertainty:
        result += (
            f" n={len(diffs)} discordant={wins + losses}"
            f" exact_sign_p_two_sided={_exact_sign_test_p(wins, losses)}"
        )
    return result


def _paired(
    tasks: list[Task],
    left: Condition,
    right: Condition,
    include_uncertainty: bool = False,
) -> str:
    diffs = [
        int(task[left].task_success) - int(task[right].task_success) for task in tasks
    ]
    return _paired_diffs(diffs, include_uncertainty)


def _paired_work_outcomes(
    group: str, tasks: list[Task], left: Condition, right: Condition
) -> None:
    metrics = (
        ("first_try_success", 0, True),
        ("retries", 1, False),
        ("re_explanations", 2, False),
        ("repeated_errors", 3, False),
        ("over_abstentions", 4, False),
    )
    pairs = [(_work_metrics(task[left]), _work_metrics(task[right])) for task in tasks]
    for name, index, higher_is_better in metrics:
        sign = 1 if higher_is_better else -1
        diffs = [sign * (a[index] - b[index]) for a, b in pairs]
        print(
            f"workload={group} C/D {name}",
            _paired_diffs(diffs, include_uncertainty=True),
        )


def report(tasks: list[Task]) -> None:
    include_uncertainty = any(
        row.work_outcome is not None for task in tasks for row in task.values()
    )
    for condition in Condition:
        print(condition.value, _summary([task[condition] for task in tasks]))
    for left, right in combinations(Condition, 2):
        print(
            f"{left}/{right}",
            _paired(tasks, left, right, include_uncertainty),
        )
    groups: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        groups[task[Condition.C].workload_group].append(task)
    for group, subset in sorted(groups.items()):
        for condition in (Condition.C, Condition.D):
            print(
                f"workload={group} {condition}",
                _summary([task[condition] for task in subset]),
            )
        print(
            f"workload={group} C/D",
            _paired(subset, Condition.C, Condition.D, include_uncertainty),
        )
        if include_uncertainty:
            _paired_work_outcomes(group, subset, Condition.C, Condition.D)
    vectors = sum(task[Condition.D].vector_calls for task in tasks)
    print(
        f"D vector calls={vectors}.",
        "Vector effect untested." if not vectors else "No removal inference.",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Aggregate measured memory traces offline."
    )
    parser.add_argument("jsonl", type=Path)
    args = parser.parse_args(argv)
    try:
        tasks = load_observations(args.jsonl)
    except OSError, UnicodeError, ValidationError, ValueError:
        print(
            "evaluation rejected: input invalid, contaminated, or unsafe",
            file=sys.stderr,
        )
        return 2
    report(tasks)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
