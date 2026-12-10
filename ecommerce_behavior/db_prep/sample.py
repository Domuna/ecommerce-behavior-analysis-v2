"""Load the accepted Phase 02 Parquet into MySQL and verify its data."""

import json
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import monotonic

import numpy as np
import pyarrow.parquet as pq
import pymysql

from ..config import DatabaseRole
from ..data_prep.parquet import PARQUET_SCHEMA, SAMPLE_FILE
from ..data_prep.pipeline import _peak_working_set
from ..data_prep.rules import EVENT_DTYPE, PARTITIONS
from ..data_prep.source import read_unique_partition
from .local import DATA, LOADER, PRIVATE_ENV, READER, V2_SCHEMA, PreparationError, sha256_file
from .provision import GRANTS, project_config

SNAPSHOT_ID = "private-snapshot-required"
PARQUET_SHA = "0" * 64
CONTENT_SHA = "0" * 64
EXPECTED_ROWS = 300
EXPECTED_USERS = 100
BEHAVIOR_COUNTS = {"pv": 230, "fav": 20, "cart": 30, "buy": 20}
BATCH_ROWS = 16_384
WRITE_LOCK = "ecommerce_behavior_v2_phase02b_sample"
FACT_INSERT = (
    "INSERT INTO sample_event (snapshot_id,user_id,item_id,category_id,behavior_type,"
    "event_time_utc,event_date_bj,event_hour_bj) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
)


@dataclass(frozen=True)
class Checkpoint:
    committed: int
    complete: bool


def connect_application(role: DatabaseRole, env_file: Path = PRIVATE_ENV, *,
                        select_database: bool = True, read_timeout: int = 180):
    config = project_config(role, env_file)
    return pymysql.connect(
        host=config.host, port=config.port, user=config.user, password=config.password,
        database=config.schema if select_database else None, charset="utf8mb4", connect_timeout=5,
        read_timeout=read_timeout,
        write_timeout=120, autocommit=False,
        init_command="SET SESSION time_zone='+00:00', SESSION sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION'",
    )


def accepted_parquet() -> Path:
    path = DATA / "v2" / SNAPSHOT_ID / SAMPLE_FILE
    if sha256_file(path) != PARQUET_SHA:
        raise PreparationError("Parquet 与 Phase 02 已验收的文件校验值不同。")
    with pq.ParquetFile(path, page_checksum_verification=True) as file:
        if file.schema_arrow != PARQUET_SCHEMA or file.metadata.num_rows != EXPECTED_ROWS:
            raise PreparationError("已验收快照的 Parquet 结构或行数不匹配。")
    return path


def _fact_rows(batch) -> list[tuple]:
    if any(col.null_count for col in batch.columns):
        raise PreparationError("Parquet 装载批次含空值。")
    values = [col.to_pylist() for col in batch.columns]
    return [
        (SNAPSHOT_ID, user, item, category, behavior, event_time.astimezone(timezone.utc).replace(tzinfo=None),
         day, hour)
        for user, item, category, behavior, event_time, day, hour in zip(*values, strict=True)
    ]


def _get_checkpoint(cursor) -> Checkpoint | None:
    cursor.execute(
        "SELECT parquet_sha256,content_sha256,expected_rows,committed_rows,status "
        "FROM snapshot_load WHERE snapshot_id=%s", (SNAPSHOT_ID,),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    parquet_hash, content_hash, expected, committed, status = row
    if ((parquet_hash, content_hash, expected) != (PARQUET_SHA, CONTENT_SHA, EXPECTED_ROWS)
            or not 0 <= committed <= EXPECTED_ROWS or status not in ("loading", "complete")
            or (status == "complete" and committed != EXPECTED_ROWS)):
        raise PreparationError("已有加载账本与已批准快照不一致。")
    cursor.execute("SELECT COUNT(*) FROM sample_event WHERE snapshot_id=%s", (SNAPSHOT_ID,))
    if cursor.fetchone()[0] != committed:
        raise PreparationError("已提交行数与加载账本不同，拒绝继续追加。")
    return Checkpoint(committed, status == "complete")


def _commit_batch(connection, cursor, rows: list[tuple], committed: int, end: int):
    try:
        cursor.executemany(FACT_INSERT, rows)
        if cursor.rowcount != len(rows):
            raise PreparationError("MySQL 批次写入行数与 Parquet 不符。")
        cursor.execute(
            "UPDATE snapshot_load SET committed_rows=%s WHERE snapshot_id=%s "
            "AND committed_rows=%s AND status='loading'", (end, SNAPSHOT_ID, committed),
        )
        if cursor.rowcount != 1:
            raise PreparationError("加载账本未按预期推进。")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _parquet_bounds(path: Path) -> tuple[datetime, datetime]:
    with pq.ParquetFile(path) as file:
        column = PARQUET_SCHEMA.get_field_index("event_time_utc")
        stats = [file.metadata.row_group(i).column(column).statistics for i in range(file.num_row_groups)]
        return (
            min(stat.min for stat in stats).astimezone(timezone.utc).replace(tzinfo=None),
            max(stat.max for stat in stats).astimezone(timezone.utc).replace(tzinfo=None),
        )


def _verify_stats(connection, path: Path) -> dict:
    condition = "FROM sample_event WHERE snapshot_id=%s"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*), COUNT(DISTINCT user_id), MIN(event_time_utc),MAX(event_time_utc),"
            "SUM(event_date_bj<>DATE(DATE_ADD(event_time_utc,INTERVAL 8 HOUR)) OR "
            "event_hour_bj<>HOUR(DATE_ADD(event_time_utc,INTERVAL 8 HOUR))) " + condition,
            (SNAPSHOT_ID,),
        )
        rows, users, first, last, bad_beijing = cursor.fetchone()
        cursor.execute("SELECT behavior_type,COUNT(*) " + condition + " GROUP BY behavior_type", (SNAPSHOT_ID,))
        behaviors = dict(cursor.fetchall())
        if ((rows, users, bad_beijing) != (EXPECTED_ROWS, EXPECTED_USERS, 0)
                or (first, last) != _parquet_bounds(path) or behaviors != BEHAVIOR_COUNTS):
            raise PreparationError("数据库行数、用户、行为或 UTC/北京时间字段核对失败。")
        lookup = ("SELECT event_time_utc,event_date_bj,event_hour_bj " + condition
                  + " ORDER BY user_id,event_time_utc,item_id,category_id,behavior_type LIMIT 5")
        try:
            cursor.execute("SET SESSION time_zone='+00:00'")
            cursor.execute(lookup, (SNAPSHOT_ID,))
            utc_session = cursor.fetchall()
            cursor.execute("SET SESSION time_zone='+08:00'")
            cursor.execute(lookup, (SNAPSHOT_ID,))
            plus_eight_session = cursor.fetchall()
        finally:
            cursor.execute("SET SESSION time_zone='+00:00'")
        if not utc_session or utc_session != plus_eight_session:
            raise PreparationError("相同时刻在两种会话时区下读取不一致。")
    return {
        "rows": rows,
        "distinct_users": users,
        "behavior_counts": behaviors,
        "utc_first": first.replace(tzinfo=timezone.utc).isoformat(),
        "utc_last": last.replace(tzinfo=timezone.utc).isoformat(),
        "incorrect_beijing_fields": int(bad_beijing),
        "timezone_invariance_probes": len(utc_session),
    }


def _verify_content(connection) -> str:
    """Reconstruct the canonical Phase 02 fingerprint from MySQL rows."""
    work = (DATA / "work").resolve()
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work, prefix="phase02b-verify-") as root:
        directory = Path(root).resolve()
        if directory.parent != work:
            raise PreparationError("内容校验暂存目录不在项目工作目录。")
        paths = [directory / f"db-{i:03}.bin" for i in range(PARTITIONS)]
        sizes = np.zeros(PARTITIONS, dtype=np.int64)
        with ExitStack() as stack:
            files = [stack.enter_context(p.open("wb")) for p in paths]
            cursor = stack.enter_context(connection.cursor(pymysql.cursors.SSCursor))
            cursor.execute(
                "SELECT user_id,item_id,category_id,behavior_type+0-1,"
                "TIMESTAMPDIFF(SECOND,'1970-01-01 00:00:00',event_time_utc) "
                "FROM sample_event WHERE snapshot_id=%s", (SNAPSHOT_ID,),
            )
            while rows := cursor.fetchmany(32_768):
                events = np.fromiter(rows, dtype=EVENT_DTYPE, count=len(rows))
                partitions = events["user_id"] % PARTITIONS
                positions = np.argsort(partitions, kind="stable")
                counts = np.bincount(partitions, minlength=PARTITIONS)
                sizes += counts
                start = 0
                for index in np.flatnonzero(counts):
                    end = start + int(counts[index])
                    files[index].write(events[positions[start:end]].tobytes())
                    start = end
        if int(sizes.sum()) != EXPECTED_ROWS:
            raise PreparationError("数据库流式读取未覆盖预期样本数量。")
        digest = sha256()
        for path, size in zip(paths, sizes, strict=True):
            events = read_unique_partition(path, int(size))
            if len(events) != size:
                raise PreparationError("数据库流式回读检测到意外的重复事件。")
            digest.update(events)
    if digest.hexdigest() != CONTENT_SHA:
        raise PreparationError("数据库五字段内容指纹与验收快照不同。")
    return digest.hexdigest()


def load_snapshot(env_file: Path, *, batch_limit: int | None = None):
    if batch_limit is not None and batch_limit < 1:
        raise PreparationError("批次数量上限必须为正整数。")
    started = monotonic()
    path = accepted_parquet()
    with connect_application("loader", env_file) as connection, connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, 0)", (WRITE_LOCK,))
        if cursor.fetchone()[0] != 1:
            raise PreparationError("已有装载进程在运行。")
        checkpoint = _get_checkpoint(cursor)
        if checkpoint and checkpoint.complete:
            print(json.dumps({"status": "verified_existing", "inserted_rows": 0, "rows": checkpoint.committed,
                              "elapsed_seconds": round(monotonic() - started, 3)}, indent=2))
            return
        if checkpoint is None:
            cursor.execute(
                "INSERT INTO snapshot_load (snapshot_id,parquet_sha256,content_sha256,expected_rows)"
                " VALUES (%s,%s,%s,%s)", (SNAPSHOT_ID, PARQUET_SHA, CONTENT_SHA, EXPECTED_ROWS),
            )
            checkpoint = Checkpoint(0, False)
        connection.commit()
        committed, offset = checkpoint.committed, 0
        batches_committed = 0
        next_report = monotonic() + 20
        with pq.ParquetFile(path, page_checksum_verification=True) as file:
            for block in file.iter_batches(batch_size=BATCH_ROWS):
                end = offset + block.num_rows
                if end > committed:
                    rows = _fact_rows(block.slice(committed - offset))
                    _commit_batch(connection, cursor, rows, committed, end)
                    committed = end
                    batches_committed += 1
                    if batches_committed == batch_limit and committed < EXPECTED_ROWS:
                        print(json.dumps({
                            "status": "paused_at_checkpoint", "previously_committed_rows": checkpoint.committed,
                            "inserted_rows": committed - checkpoint.committed, "committed_rows": committed,
                            "elapsed_seconds": round(monotonic() - started, 3),
                        }, indent=2))
                        return
                    if monotonic() >= next_report:
                        print(f"已事务提交 {committed:,}/{EXPECTED_ROWS:,} 行。", flush=True)
                        next_report = monotonic() + 20
                offset = end
        insert_seconds = monotonic() - started
        print("分批写入完成，正在核对数据库数据。", flush=True)
        stats = _verify_stats(connection, path)
        digest = _verify_content(connection)
        cursor.execute(
            "UPDATE snapshot_load SET status='complete',completed_at_utc=UTC_TIMESTAMP(6) "
            "WHERE snapshot_id=%s AND committed_rows=%s AND status='loading'", (SNAPSHOT_ID, EXPECTED_ROWS),
        )
        if cursor.rowcount != 1:
            raise PreparationError("未能提交快照完成状态。")
        connection.commit()
    print(json.dumps({
        "status": "complete", "inserted_rows": committed - checkpoint.committed,
        "previously_committed_rows": checkpoint.committed, "committed_batches_this_run": batches_committed,
        "insert_and_checkpoint_seconds": round(insert_seconds, 3),
        "elapsed_seconds_including_verification": round(monotonic() - started, 3),
        "peak_client_working_set_bytes": _peak_working_set(),
        "verification_partition_stage_bytes": EXPECTED_ROWS * EVENT_DTYPE.itemsize,
        "sample_sha256": digest, **stats,
    }, ensure_ascii=False, indent=2))


def _verify_privileges(connection, user: str):
    with connection.cursor() as cursor:
        cursor.execute("SHOW GRANTS")
        grants = [row[0] for row in cursor.fetchall()]
        observed = {}
        for grant in grants:
            if grant.startswith("GRANT USAGE ON *.* TO ") and " WITH " not in grant:
                continue
            rights, sep, suffix = grant.removeprefix("GRANT ").partition(" ON ")
            target = suffix.partition(" TO ")[0]
            if not sep or not target.startswith(f"`{V2_SCHEMA}`.`") or " WITH " in grant:
                raise PreparationError("专用账号存在超出预期的数据库权限。")
            observed[target.removeprefix(f"`{V2_SCHEMA}`.`").removesuffix("`")] = {
                privilege.strip() for privilege in rights.split(",")
            }
        if observed != GRANTS[user]:
            raise PreparationError("专用账号的实际权限与设计不同。")
        try:
            cursor.execute("SELECT user_id FROM taobao_data.user_behavior_sample LIMIT 0")
        except pymysql.MySQLError as error:
            if error.args[0] not in (1044, 1142):
                raise
        else:
            raise PreparationError("专用账号能够读取旧库，隔离检查失败。")
        return {table: sorted(rights) for table, rights in observed.items()}


def verify_snapshot(env_file: Path):
    path = accepted_parquet()
    with connect_application("reader", env_file) as reader:
        with reader.cursor() as cursor:
            checkpoint = _get_checkpoint(cursor)
            if not checkpoint or not checkpoint.complete:
                raise PreparationError("样本加载尚未标记完成。")
            stats = _verify_stats(reader, path)
            privilege_reader = _verify_privileges(reader, READER)
            cursor.execute("SET SESSION information_schema_stats_expiry=0")
            cursor.execute(
                """SELECT TABLE_NAME,DATA_LENGTH,INDEX_LENGTH
                   FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s
                   ORDER BY TABLE_NAME""", (V2_SCHEMA,),
            )
            storage = [{"table": table, "data_bytes": data, "secondary_index_bytes": index}
                       for table, data, index in cursor.fetchall()]
    with connect_application("loader", env_file) as loader:
        privilege_loader = _verify_privileges(loader, LOADER)
    print(json.dumps({"database": V2_SCHEMA, **stats, "reader_grants": privilege_reader,
                      "loader_grants": privilege_loader, "storage_estimates": storage},
                     ensure_ascii=False, indent=2))
