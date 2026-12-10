"""Sample storage and a full read-back check against the deduplicated source."""

from collections import Counter
from hashlib import sha256
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .rules import (
    BEHAVIOR_FIELD,
    BEHAVIORS,
    END_SECONDS,
    EVENT_DTYPE,
    ID_FIELDS,
    SECONDS_PER_DAY,
    START_SECONDS,
    TIMESTAMP_FIELD,
    beijing_calendar,
    is_sampled,
)

PARQUET_SCHEMA = pa.schema([
    *(pa.field(name, pa.int64(), nullable=False) for name in ID_FIELDS),
    pa.field(BEHAVIOR_FIELD, pa.string(), nullable=False),
    pa.field("event_time_utc", pa.timestamp("ms", tz="UTC"), nullable=False),
    pa.field("event_date_bj", pa.date32(), nullable=False),
    pa.field("event_hour_bj", pa.uint8(), nullable=False),
])
BEHAVIOR_VALUES = pa.array(BEHAVIORS)
SAMPLE_FILE = "sample_events.parquet"


def sample_table(events: np.ndarray) -> pa.Table:
    seconds = events[TIMESTAMP_FIELD]
    days, day_seconds = beijing_calendar(seconds)
    return pa.Table.from_arrays([
        *(pa.array(events[name]) for name in ID_FIELDS),
        pc.take(BEHAVIOR_VALUES, pa.array(events[BEHAVIOR_FIELD])),
        pa.array(seconds * 1000).cast(PARQUET_SCHEMA.field("event_time_utc").type),
        pa.array(days, type=pa.int32()).cast(pa.date32()),
        pa.array(day_seconds // (SECONDS_PER_DAY // 24), type=pa.uint8()),
    ], schema=PARQUET_SCHEMA)


def verify_parquet(path: Path, sample_hash: str, expected_per_user: dict[int, int]) -> dict:
    digest = sha256()
    actual_per_user = Counter()
    total_rows = 0
    with pq.ParquetFile(path, page_checksum_verification=True) as parquet:
        if not parquet.schema_arrow.equals(PARQUET_SCHEMA):
            raise ValueError("Parquet 字段、精度或非空约束与快照结构不一致。")
        batches = parquet.iter_batches(batch_size=65_536) if parquet.num_row_groups else ()
        for batch in batches:
            if any(column.null_count for column in batch.columns):
                raise ValueError("Parquet 存在空字段。")
            events = np.empty(batch.num_rows, dtype=EVENT_DTYPE)
            for name in ID_FIELDS:
                events[name] = batch[name].to_numpy()
            codes = pc.index_in(batch[BEHAVIOR_FIELD], value_set=BEHAVIOR_VALUES)
            if codes.null_count:
                raise ValueError("Parquet 存在未知行为。")
            events[BEHAVIOR_FIELD] = codes.to_numpy()
            milliseconds = batch["event_time_utc"].cast(pa.int64()).to_numpy()
            if np.any((milliseconds < START_SECONDS * 1000) | (milliseconds >= END_SECONDS * 1000)):
                raise ValueError("Parquet 存在业务窗口之外的事件。")
            if np.any(milliseconds % 1000):
                raise ValueError("Parquet 存在原始数据未提供的亚秒精度。")
            events[TIMESTAMP_FIELD] = milliseconds // 1000
            days, day_seconds = beijing_calendar(events[TIMESTAMP_FIELD])
            stored_days = batch["event_date_bj"].cast(pa.int32()).to_numpy()
            stored_hours = batch["event_hour_bj"].to_numpy()
            if not np.array_equal(stored_days, days) or not np.array_equal(stored_hours, day_seconds // 3600):
                raise ValueError("Parquet 北京时间派生字段未通过时间核对。")
            digest.update(events)
            users, counts = np.unique(events["user_id"], return_counts=True)
            actual_per_user.update(dict(zip(users.tolist(), counts.tolist())))
            total_rows += batch.num_rows

        if total_rows != parquet.metadata.num_rows or actual_per_user != expected_per_user:
            raise ValueError("Parquet 回读的事件数或逐用户计数与源快照不一致。")
        if any(not is_sampled(user_id) for user_id in actual_per_user):
            raise ValueError("Parquet 存在不符合稳定抽样规则的用户。")
        if digest.hexdigest() != sample_hash:
            raise ValueError("Parquet 回读的五字段数据指纹与源快照不一致。")
        return {
            "rows_read_back": total_rows,
            "users_with_matching_source_event_counts": len(actual_per_user),
            "row_groups": parquet.num_row_groups,
            "non_sampled_users_found": 0,
            "schema": [{"name": field.name, "type": str(field.type), "nullable": field.nullable}
                       for field in parquet.schema_arrow],
        }
