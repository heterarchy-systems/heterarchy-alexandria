"""Real PyO3 retrieval-kernel parity against the frozen pre-cutover corpus."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sysconfig
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Protocol, cast

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
CORPUS_PATH = REPOSITORY_ROOT / "native/corpora/retrieval_kernel/v1/cases.json"
MODULE_NAME = "heterarchy_alexandria_native"


type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]


class NativeModule(Protocol):
    """Narrow dynamic extension surface used by this parity gate."""

    def compute_contract_version(self) -> int: ...

    def retrieval_hybrid_candidate_limit(self, limit: int) -> int: ...

    def retrieval_merge_hybrid_indices(
        self,
        fts_context_ids: list[str],
        vector_context_ids: list[str],
        limit: int,
    ) -> list[tuple[str, int, int | None, int | None, float]]: ...

    def retrieval_merge_hybrid_indices_with_trace(
        self,
        fts_context_ids: list[str],
        vector_context_ids: list[str],
        limit: int,
    ) -> tuple[
        list[tuple[str, int, int | None, int | None, float]],
        tuple[int, int, int, int, int, int, int, int, int, int, int],
    ]: ...

    def retrieval_rank_best_indices(
        self,
        candidates: list[tuple[str, float]],
        limit: int,
    ) -> list[tuple[int, float]]: ...

    def retrieval_plan_stitched_chunks(
        self,
        candidates: list[tuple[int, int | None, int | None, bool, bool]],
        byte_budget: int,
        record_budget: int,
        max_chunks_per_context: int,
        max_context_byte_share_pct: int,
    ) -> list[tuple[bool, bool, bool]]: ...


def main() -> int:
    corpus = _load_json_object(CORPUS_PATH)
    if corpus.get("schema_version") != 1:
        raise AssertionError("retrieval kernel corpus schema version must be 1")
    if corpus.get("feature") != "retrieval_kernel":
        raise AssertionError("retrieval kernel corpus feature identity drifted")

    call_count = 0
    with tempfile.TemporaryDirectory(
        prefix="heterarchy-alexandria-native-"
    ) as directory:
        native = _load_native_module(Path(directory))
        if native.compute_contract_version() != 1:
            raise AssertionError("native compute contract version must be 1")
        if hasattr(native, "compute_retrieval_kernel_json"):
            raise AssertionError(
                "superseded compute_retrieval_kernel_json is still exposed"
            )

        for raw_case in _require_list(corpus, "candidate_limit_cases"):
            case = _require_object(raw_case)
            actual_limit = native.retrieval_hybrid_candidate_limit(
                _require_int(case, "limit")
            )
            call_count += 1
            if actual_limit != _require_int(case, "expected"):
                raise AssertionError(
                    f"hybrid_candidate_limit mismatch: {actual_limit!r} != {case['expected']!r}"
                )

        for raw_case in _require_list(corpus, "fusion_cases"):
            case = _require_object(raw_case)
            compact = native.retrieval_merge_hybrid_indices(
                _context_ids(_require_list(case, "fts_matches")),
                _context_ids(_require_list(case, "vector_matches")),
                _require_int(case, "limit"),
            )
            call_count += 1
            _assert_compact_fusion(
                compact,
                expected=_require_list(case, "expected"),
                fts_matches=_require_list(case, "fts_matches"),
                vector_matches=_require_list(case, "vector_matches"),
            )
            traced_compact, trace = native.retrieval_merge_hybrid_indices_with_trace(
                _context_ids(_require_list(case, "fts_matches")),
                _context_ids(_require_list(case, "vector_matches")),
                _require_int(case, "limit"),
            )
            call_count += 1
            if traced_compact != compact:
                raise AssertionError(
                    f"traced compact fusion result drift: {traced_compact!r} != {compact!r}"
                )
            _assert_compact_fusion_trace(
                trace,
                compact=compact,
                fts_matches=_require_list(case, "fts_matches"),
                vector_matches=_require_list(case, "vector_matches"),
            )

        for raw_case in _require_list(corpus, "best_match_cases"):
            case = _require_object(raw_case)
            candidates = [
                (
                    _require_string(_require_object(match), "context_id"),
                    _require_float(_require_object(match), "score"),
                )
                for match in _require_list(case, "matches")
            ]
            actual_best = native.retrieval_rank_best_indices(
                candidates,
                _require_int(case, "limit"),
            )
            call_count += 1
            expected_best = [
                (
                    _require_int(_require_object(row), "candidate_index"),
                    _require_float(_require_object(row), "score"),
                )
                for row in _require_list(case, "expected")
            ]
            if actual_best != expected_best:
                raise AssertionError(
                    f"compact rank_best mismatch: {actual_best!r} != {expected_best!r}"
                )

        stitch_calls = _assert_stitching_parity(native)
        call_count += stitch_calls

    print(
        "retrieval-kernel-ffi-parity: PASS "
        f"candidate_limit={len(_require_list(corpus, 'candidate_limit_cases'))} "
        f"compact_fusion={len(_require_list(corpus, 'fusion_cases'))} "
        f"compact_trace_fusion={len(_require_list(corpus, 'fusion_cases'))} "
        f"best={len(_require_list(corpus, 'best_match_cases'))} "
        f"stitch={stitch_calls} "
        f"call_count={call_count}"
    )
    return 0


def _assert_stitching_parity(native: NativeModule) -> int:
    calls = 0

    diversity = native.retrieval_plan_stitched_chunks(
        [(200, 200, 200, True, True)] * 5,
        1_200,
        5,
        3,
        40,
    )
    calls += 1
    expected_diversity = [
        (False, True, True),
        (False, True, False),
        (False, True, False),
        (False, True, False),
        (False, True, False),
    ]
    if diversity != expected_diversity:
        raise AssertionError(
            f"stitching diversity floor mismatch: {diversity!r} != {expected_diversity!r}"
        )

    share_cap = native.retrieval_plan_stitched_chunks(
        [
            (200, 150, 150, True, True),
            (100, 100, 100, True, True),
        ],
        1_000,
        5,
        3,
        40,
    )
    calls += 1
    expected_share_cap = [(False, True, True), (True, True, True)]
    if share_cap != expected_share_cap:
        raise AssertionError(
            f"stitching share cap mismatch: {share_cap!r} != {expected_share_cap!r}"
        )

    same_heading = native.retrieval_plan_stitched_chunks(
        [(200, 100, 100, True, False)],
        300,
        5,
        3,
        100,
    )
    calls += 1
    if same_heading != [(True, True, False)]:
        raise AssertionError(
            f"stitching same-heading priority mismatch: {same_heading!r}"
        )

    tie_break = native.retrieval_plan_stitched_chunks(
        [(200, 100, 100, False, False)],
        300,
        5,
        3,
        100,
    )
    calls += 1
    if tie_break != [(False, True, True)]:
        raise AssertionError(f"stitching forward tie-break mismatch: {tie_break!r}")

    for max_chunks, share_pct in ((0, 40), (3, 0), (3, 101)):
        calls += 1
        try:
            native.retrieval_plan_stitched_chunks(
                [],
                1_000,
                5,
                max_chunks,
                share_pct,
            )
        except ValueError as error:
            if "NATIVE_RETRIEVAL_KERNEL_RESULT_ERROR:" not in str(error):
                raise AssertionError(
                    f"unexpected stitching ValueError format: {error!r}"
                ) from error
        else:
            raise AssertionError(
                f"invalid stitching parameters ({max_chunks}, {share_pct}) did not raise ValueError"
            )

    return calls


def _context_ids(matches: list[JsonValue]) -> list[str]:
    return [_require_string(_require_object(match), "context_id") for match in matches]


def _assert_compact_fusion(
    actual: list[tuple[str, int, int | None, int | None, float]],
    *,
    expected: list[JsonValue],
    fts_matches: list[JsonValue],
    vector_matches: list[JsonValue],
) -> None:
    fts_first = _first_unique_indexes(fts_matches)
    vector_first = _first_unique_indexes(vector_matches)
    expected_rows: list[tuple[str, int, int | None, int | None, float]] = []
    for raw in expected:
        item = _require_object(raw)
        context_id = _require_string(item, "context_id")
        representative = _require_object(item.get("representative"))
        lane = _require_string(representative, "lane")
        lane_index = _require_int(representative, "lane_index")
        score_value = item.get("score")
        if not isinstance(score_value, (int, float)) or isinstance(score_value, bool):
            raise TypeError("expected numeric fusion score")
        expected_rows.append(
            (
                lane,
                lane_index,
                fts_first.get(context_id),
                vector_first.get(context_id),
                float(score_value),
            )
        )
    if actual != expected_rows:
        raise AssertionError(
            f"compact merge_hybrid real-extension mismatch: {actual!r} != {expected_rows!r}"
        )


def _assert_compact_fusion_trace(
    actual: tuple[int, int, int, int, int, int, int, int, int, int, int],
    *,
    compact: list[tuple[str, int, int | None, int | None, float]],
    fts_matches: list[JsonValue],
    vector_matches: list[JsonValue],
) -> None:
    fts_ids = _context_ids(fts_matches)
    vector_ids = _context_ids(vector_matches)
    fts_unique = set(fts_ids)
    vector_unique = set(vector_ids)
    representative_fts = sum(1 for row in compact if row[0] == "fts")
    representative_vector = sum(1 for row in compact if row[0] == "vector")
    expected = (
        len(fts_ids),
        len(vector_ids),
        len(fts_unique),
        len(vector_unique),
        len(fts_ids) - len(fts_unique),
        len(vector_ids) - len(vector_unique),
        len(fts_unique | vector_unique),
        len(fts_unique & vector_unique),
        len(compact),
        representative_fts,
        representative_vector,
    )
    if actual != expected:
        raise AssertionError(
            f"compact merge_hybrid trace mismatch: {actual!r} != {expected!r}"
        )


def _first_unique_indexes(matches: list[JsonValue]) -> dict[str, int]:
    indexes: dict[str, int] = {}
    for index, raw in enumerate(matches):
        context_id = _require_string(_require_object(raw), "context_id")
        indexes.setdefault(context_id, index)
    return indexes


def _load_native_module(temp_root: Path) -> NativeModule:
    library = _native_library_path()
    suffix_value = sysconfig.get_config_var("EXT_SUFFIX")
    if not isinstance(suffix_value, str) or not suffix_value:
        raise RuntimeError("Python EXT_SUFFIX is unavailable")
    destination = temp_root / f"{MODULE_NAME}{suffix_value}"
    shutil.copy2(library, destination)
    specification = importlib.util.spec_from_file_location(MODULE_NAME, destination)
    if specification is None or specification.loader is None:
        raise RuntimeError(f"unable to load native extension from {destination}")
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    if not isinstance(module, ModuleType):
        raise RuntimeError("native extension loader returned an invalid module")
    loaded_path = Path(str(module.__file__)).resolve()
    if loaded_path != destination.resolve():
        raise RuntimeError(f"native provenance mismatch: loaded {loaded_path}")
    return cast(NativeModule, module)


def _native_library_path() -> Path:
    configured = os.environ.get("HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY")
    if configured:
        path = Path(configured).resolve()
        if path.is_file():
            return path
        raise FileNotFoundError(f"configured native library does not exist: {path}")
    target = REPOSITORY_ROOT / "native/target/debug"
    for name in (
        "libheterarchy_alexandria_native.dylib",
        "libheterarchy_alexandria_native.so",
        "heterarchy_alexandria_native.dll",
    ):
        candidate = target / name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"native extension artifact is missing under {target}")


def _load_json_object(path: Path) -> dict[str, JsonValue]:
    return _require_object(
        cast(JsonValue, json.loads(path.read_text(encoding="utf-8")))
    )


def _require_float(value: dict[str, JsonValue], key: str) -> float:
    candidate = value.get(key)
    if isinstance(candidate, bool) or not isinstance(candidate, int | float):
        raise TypeError(f"expected JSON number at {key}")
    return float(candidate)


def _require_object(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise TypeError("expected JSON object")
    return value


def _require_list(value: dict[str, JsonValue], key: str) -> list[JsonValue]:
    candidate = value.get(key)
    if not isinstance(candidate, list):
        raise TypeError(f"expected JSON list at {key}")
    return candidate


def _require_int(value: dict[str, JsonValue], key: str) -> int:
    candidate = value.get(key)
    if not isinstance(candidate, int) or isinstance(candidate, bool):
        raise TypeError(f"expected JSON integer at {key}")
    return candidate


def _require_string(value: dict[str, JsonValue], key: str) -> str:
    candidate = value.get(key)
    if not isinstance(candidate, str):
        raise TypeError(f"expected JSON string at {key}")
    return candidate


if __name__ == "__main__":
    raise SystemExit(main())
