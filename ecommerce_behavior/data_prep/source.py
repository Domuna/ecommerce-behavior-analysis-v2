"""Stream CSV records from a ZIP and partition valid event rows by user."""

from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from time import monotonic
from zipfile import ZipFile

import numpy as np
import pyarrow as pa
from pyarrow import compute as pc, csv

from .rules import (
    BEHAVIOR_FIELD,
    BEHAVIORS,
    END_SECONDS,
    EVENT_DTYPE,
    EVENT_FIELDS,
    ID_FIELDS,
    PARTITIONS,
    START_SECONDS,
    TIMESTAMP_FIELD,
)


def _integer_column(column: pa.Array) -> tuple[np.ndarray, np.ndarray]:
    text = pc.cast(column, pa.string(), safe=False)
    try:
        integers = pc.cast(text, pa.int64())
        return pc.fill_null(integers, 0).to_numpy(), pc.is_valid(integers).to_numpy(zero_copy_only=False)
    except pa.ArrowInvalid:
        # Keep bad fields local to the affected block. The fallback mirrors
        # Arrow's signed decimal and int64 rules, including leading zeros.
        values = np.zeros(len(column), dtype=np.int64)
        valid = np.zeros(len(column), dtype=bool)
        for index, raw in enumerate(column.to_pylist()):
            if raw is None:
                continue
            negative = raw.startswith(b"-")
            digits = raw[1:] if negative else raw
            if not digits.isdigit():
                continue
            digits = digits.lstrip(b"0")
            if len(digits) > 19:
                continue
            value = int(digits or b"0")
            value = -value if negative else value
            if -(1 << 63) <= value < (1 << 63):
                values[index], valid[index] = value, True
        return values, valid


def _classify_batch(
    batch: pa.RecordBatch, counts: Counter, issues: Counter, behavior_counts: np.ndarray
) -> tuple[np.ndarray, tuple[int, int] | None]:
    missing = np.zeros(batch.num_rows, dtype=bool)
    invalid = np.zeros(batch.num_rows, dtype=bool)
    fields = {}
    for name in EVENT_FIELDS:
        column = batch[name]
        nulls = pc.is_null(column).to_numpy(zero_copy_only=False)
        issues[f"{name}_missing"] += int(np.count_nonzero(nulls))
        missing |= nulls
        if name == BEHAVIOR_FIELD:
            values = np.full(len(column), len(BEHAVIORS), dtype=np.uint8)
            for code, behavior in enumerate(BEHAVIORS):
                matches = pc.fill_null(pc.equal(column, behavior.encode("ascii")), False)
                values[matches.to_numpy(zero_copy_only=False)] = code
            bad = (values == len(BEHAVIORS)) & ~nulls
            issues["unknown_behavior"] += int(np.count_nonzero(bad))
        else:
            values, parsed = _integer_column(column)
            bad = ~parsed & ~nulls
            issues[f"{name}_invalid_integer"] += int(np.count_nonzero(bad))
            if name in ID_FIELDS:
                nonpositive = parsed & (values <= 0)
                issues[f"{name}_nonpositive"] += int(np.count_nonzero(nonpositive))
                bad |= nonpositive
        invalid |= bad
        fields[name] = values

    valid = ~(missing | invalid)
    seconds = fields[TIMESTAMP_FIELD]
    early = seconds < START_SECONDS
    late = seconds >= END_SECONDS
    in_window = valid & ~early & ~late
    counts["five_field_rows"] += batch.num_rows
    counts["missing_value_rows"] += int(np.count_nonzero(missing))
    counts["invalid_value_rows_excluding_missing"] += int(np.count_nonzero(invalid & ~missing))
    counts["valid_field_rows"] += int(np.count_nonzero(valid))
    counts["before_window"] += int(np.count_nonzero(valid & early))
    counts["after_window"] += int(np.count_nonzero(valid & late))
    counts["within_window_before_dedup"] += int(np.count_nonzero(in_window))
    behavior_counts += np.bincount(fields[BEHAVIOR_FIELD][valid], minlength=len(BEHAVIORS))
    good_seconds = seconds[valid]
    limits = (int(good_seconds.min()), int(good_seconds.max())) if good_seconds.size else None

    events = np.empty(int(np.count_nonzero(in_window)), dtype=EVENT_DTYPE)
    for name, values in fields.items():
        events[name] = values[in_window]
    return events, limits


def stage_archive(archive: Path, block_size: int, work_dir: Path, progress) -> dict:
    counts = Counter(
        dict.fromkeys(
            (
                "five_field_rows",
                "wrong_field_count_rows",
                "missing_value_rows",
                "invalid_value_rows_excluding_missing",
                "valid_field_rows",
                "before_window",
                "after_window",
                "within_window_before_dedup",
            ),
            0,
        )
    )
    issues = Counter()
    behavior_counts = np.zeros(len(BEHAVIORS), dtype=np.int64)
    rows_by_partition = np.zeros(PARTITIONS, dtype=np.int64)
    bounds = None
    next_report = monotonic() + 15

    def skip_malformed(_row):
        counts["wrong_field_count_rows"] += 1
        return "skip"

    with ZipFile(archive) as zipped, ExitStack() as stack:
        members = [p for p in zipped.infolist() if not p.is_dir() and p.filename.lower().endswith(".csv")]
        if len(members) != 1:
            raise ValueError("ZIP 须包含一个无表头的 CSV 数据文件。")
        member = members[0]
        source = stack.enter_context(zipped.open(member))
        files = [stack.enter_context((work_dir / f"events-{i:03}.bin").open("wb")) for i in range(PARTITIONS)]
        batches = csv.open_csv(
            source,
            read_options=csv.ReadOptions(use_threads=False, block_size=block_size, column_names=list(EVENT_FIELDS)),
            parse_options=csv.ParseOptions(ignore_empty_lines=False, invalid_row_handler=skip_malformed),
            convert_options=csv.ConvertOptions(
                column_types={name: pa.binary() for name in EVENT_FIELDS},
                strings_can_be_null=True,
                null_values=[""],
            ),
        )
        for batch in batches:
            events, limits = _classify_batch(batch, counts, issues, behavior_counts)
            if limits is not None:
                bounds = limits if bounds is None else (min(bounds[0], limits[0]), max(bounds[1], limits[1]))
            partition = (events["user_id"] % PARTITIONS).astype(np.uint8)
            order = np.argsort(partition, kind="stable")
            sizes = np.bincount(partition, minlength=PARTITIONS)
            rows_by_partition += sizes
            offset = 0
            for index in np.flatnonzero(sizes):
                end = offset + int(sizes[index])
                files[index].write(events[order[offset:end]].tobytes())
                offset = end
            if monotonic() >= next_report:
                progress(f"已扫描 {counts['five_field_rows'] + counts['wrong_field_count_rows']:,} 行")
                next_report = monotonic() + 15

    counts["raw_rows"] = counts["five_field_rows"] + counts["wrong_field_count_rows"]
    counts["out_of_window"] = counts["before_window"] + counts["after_window"]
    discarded = (
        counts["wrong_field_count_rows"]
        + counts["missing_value_rows"]
        + counts["invalid_value_rows_excluding_missing"]
        + counts["out_of_window"]
    )
    if counts["raw_rows"] != discarded + int(rows_by_partition.sum()):
        raise ValueError("输入质量计数与分区行数不一致。")
    return {
        **counts,
        "field_issues": dict(issues),
        "valid_field_behavior_counts_before_window_filter": dict(zip(BEHAVIORS, behavior_counts.tolist())),
        "valid_field_timestamp_bounds_utc_seconds": bounds,
        "input_csv": {"name": member.filename, "uncompressed_bytes": member.file_size},
        "staged_partition_rows": rows_by_partition.tolist(),
    }


def read_unique_partition(path: Path, expected_rows: int) -> np.ndarray:
    if path.stat().st_size != expected_rows * EVENT_DTYPE.itemsize:
        raise ValueError(f"暂存分区 {path.name} 的大小不符合预期。")
    records = np.fromfile(path, dtype=EVENT_DTYPE)
    if not len(records):
        return records
    order = np.lexsort(tuple(records[name] for name in reversed(EVENT_FIELDS)))
    sorted_events = records[order]
    keep = np.empty(len(sorted_events), dtype=bool)
    keep[0] = True
    keep[1:] = sorted_events[1:] != sorted_events[:-1]
    return sorted_events[keep]
