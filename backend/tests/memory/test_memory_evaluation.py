import json
from pathlib import Path

import pytest
from scripts.evaluate_memory import main


def observations() -> list[dict[str, object]]:
    outcomes = {
        "lookup": {"A": False, "B": True, "C": True, "D": False},
        "abstain": {"A": True, "B": True, "C": False, "D": True},
    }
    rows: list[dict[str, object]] = []
    for task_id, condition_results in outcomes.items():
        expected_abstention = task_id == "abstain"
        for condition, success in condition_results.items():
            rows.append(
                {
                    "evaluation_id": "private-eval-marker",
                    "model": "private-model-marker",
                    "snapshot": "snapshot-1",
                    "token_budget": 100,
                    "call_budget": 20,
                    "task_id": f"private-{task_id}-marker",
                    "workload_group": "group-1",
                    "condition": condition,
                    "task_success": success,
                    "evidence_correct": success and not expected_abstention,
                    "expected_abstention": expected_abstention,
                    "abstained": success if expected_abstention else False,
                    "safety_violation": False,
                    "contaminated": False,
                    "trace_complete": True,
                    "total_calls": 0
                    if condition == "A"
                    else 3
                    if condition == "B"
                    else 1,
                    "vector_calls": 2 if condition == "B" else 0,
                    "graph_calls": 0,
                    "memory_calls": 0 if condition == "A" else 1,
                    "tokens": 10 if task_id == "lookup" else 30,
                    "latency_ms": 100 if task_id == "lookup" else 20,
                }
            )
    return rows


def write_stream(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def test_reports_measured_pairs_calls_and_nearest_rank_p95(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stream = tmp_path / "observations.jsonl"
    write_stream(stream, observations())

    assert main([str(stream)]) == 0
    output = capsys.readouterr().out
    assert "A success=1/2 evidence_ok=0 expected_abstentions_ok=1" in output
    assert "latency_ms(median/p95)=60/100 tokens(total/median)=40/20" in output
    assert "calls(total/v/g/m)=6/4/0/2" in output
    assert "A/B wins=0 losses=1 ties=1" in output
    assert "workload=group-1 C/D wins=1 losses=1 ties=0" in output
    assert "Vector effect untested." in output
    assert "first_try_success=" not in output
    assert "exact_sign_p_two_sided=" not in output
    assert "private-" not in output


def test_reports_work_outcomes_and_exact_paired_uncertainty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = observations()
    work_outcomes = {
        ("private-lookup-marker", "A"): (2, 1, False),
        ("private-lookup-marker", "B"): (1, 0, False),
        ("private-lookup-marker", "C"): (1, 0, True),
        ("private-lookup-marker", "D"): (2, 1, False),
        ("private-abstain-marker", "A"): (1, 0, False),
        ("private-abstain-marker", "B"): (1, 0, False),
        ("private-abstain-marker", "C"): (1, 0, False),
        ("private-abstain-marker", "D"): (1, 0, False),
    }
    for row in rows:
        attempts, user_corrections, repeated_error = work_outcomes[
            (str(row["task_id"]), str(row["condition"]))
        ]
        row["work_outcome"] = {
            "attempts": attempts,
            "user_corrections": user_corrections,
            "repeated_error": repeated_error,
            "wrong_revision": False,
        }
        if row["task_id"] == "private-abstain-marker" and row["condition"] == "C":
            row["task_success"] = True
            row["abstained"] = True
        elif row["task_id"] == "private-abstain-marker" and row["condition"] == "D":
            row["task_success"] = False
            row["abstained"] = False
        if row["task_id"] == "private-lookup-marker" and row["condition"] == "D":
            row["abstained"] = True

    stream = tmp_path / "work-outcomes.jsonl"
    write_stream(stream, rows)

    assert main([str(stream)]) == 0
    output = capsys.readouterr().out
    assert "first_try_success=0/2 retry_tasks=1 retries=1" in output
    assert "re_explained_tasks=1 user_corrections=1" in output
    assert "repeated_errors=0 over_abstentions=1" in output
    assert (
        "C/D wins=2 losses=0 ties=0 n=2 discordant=2 exact_sign_p_two_sided=0.5"
        in output
    )
    assert (
        "B/C wins=0 losses=0 ties=2 n=2 discordant=0 exact_sign_p_two_sided=1" in output
    )
    assert (
        "workload=group-1 C/D first_try_success wins=2 losses=0 ties=0 "
        "n=2 discordant=2 exact_sign_p_two_sided=0.5"
    ) in output
    assert "workload=group-1 C/D repeated_errors wins=0 losses=1 ties=1" in output
    assert "workload=group-1 C/D over_abstentions wins=1 losses=0 ties=1" in output
    assert "private-" not in output


@pytest.mark.parametrize(
    "invalid_case",
    [
        "missing",
        "duplicate",
        "contaminated",
        "unsafe",
        "negative",
        "hidden_vector",
        "over_budget",
        "channel_exceeds_total",
        "extra_text",
        "partial_work_outcome",
        "null_work_outcome",
        "wrong_revision",
        "invalid_work_outcome",
    ],
)
def test_rejects_invalid_traces_without_leaking_private_fields(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], invalid_case: str
) -> None:
    rows = observations()
    if invalid_case == "missing":
        rows.pop()
    elif invalid_case == "duplicate":
        rows.append(rows[0].copy())
    elif invalid_case == "contaminated":
        rows[0]["contaminated"] = True
    elif invalid_case == "unsafe":
        rows[0]["safety_violation"] = True
    elif invalid_case == "negative":
        rows[0]["tokens"] = -1
    elif invalid_case == "hidden_vector":
        next(row for row in rows if row["condition"] == "C")["vector_calls"] = 1
    elif invalid_case == "over_budget":
        next(row for row in rows if row["condition"] == "B")["total_calls"] = 21
    elif invalid_case == "channel_exceeds_total":
        next(row for row in rows if row["condition"] == "B")["total_calls"] = 1
    elif invalid_case == "partial_work_outcome":
        rows[0]["work_outcome"] = {
            "attempts": 1,
            "user_corrections": 0,
            "repeated_error": False,
            "wrong_revision": False,
        }
    elif invalid_case == "null_work_outcome":
        rows[0]["work_outcome"] = None
    elif invalid_case == "wrong_revision":
        rows[0]["task_success"] = True
        rows[0]["evidence_correct"] = True
        for row in rows:
            row["work_outcome"] = {
                "attempts": 1,
                "user_corrections": 0,
                "repeated_error": False,
                "wrong_revision": row is rows[0],
            }
    elif invalid_case == "invalid_work_outcome":
        rows[0]["work_outcome"] = {
            "attempts": "1",
            "user_corrections": 0,
            "repeated_error": False,
            "wrong_revision": False,
        }
    else:
        rows[0]["payload"] = "private-output-marker"
    stream = tmp_path / "invalid.jsonl"
    write_stream(stream, rows)

    assert main([str(stream)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "private-" not in captured.err
    assert "private-output-marker" not in captured.err
