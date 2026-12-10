"""Create a private logical backup and compare a separate, real restore."""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from ..data_prep.rules import BEIJING
from .local import (
    DATA,
    LEGACY_SCHEMA,
    PreparationError,
    admin_query,
    mysql_identifier,
    prepare_private_dir,
    run_mysql,
    sha256_file,
)

LEGACY_TABLES = (
    "category_detail", "date_hour_behavior", "funnel_summary", "item_detail",
    "popular_categories", "popular_cateitems", "popular_items", "pv_uv_puv",
    "retention_rate", "rfm_model", "user_behavior_sample",
)
PHASE01_CONTENT_HASH = "0" * 64


def database_fingerprint(schema: str) -> dict:
    scope = mysql_identifier(schema)
    table_query = admin_query(
        f"""
        SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_COLLATION
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA='{schema}' ORDER BY TABLE_NAME;
        SELECT COUNT(*), (SELECT COUNT(*) FROM information_schema.REFERENTIAL_CONSTRAINTS
                          WHERE CONSTRAINT_SCHEMA='{schema}')
        FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA='{schema}';
        """,
        "检查旧资产对象",
    )
    table_rows, guards = table_query[:-1], table_query[-1]
    if tuple(row[0] for row in table_rows) != LEGACY_TABLES or any(
        row[1:3] != ("BASE TABLE", "InnoDB") for row in table_rows
    ) or guards != ("0", "0"):
        raise PreparationError("数据库对象与已审核的 11 张 InnoDB 原表不符，已停止备份或恢复步骤。")

    metadata = admin_query(
        f"""
        SELECT 'COLUMN', TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE,
               IF(COLUMN_DEFAULT IS NULL, 'NULL', CONCAT('HEX:', HEX(COLUMN_DEFAULT))),
               EXTRA, ORDINAL_POSITION, COALESCE(COLLATION_NAME, '-')
        FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='{schema}'
        ORDER BY TABLE_NAME,ORDINAL_POSITION;
        SELECT 'INDEX', TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX,
               COALESCE(COLUMN_NAME, '-'), COALESCE(SUB_PART, '-'), INDEX_TYPE, IS_VISIBLE
        FROM information_schema.STATISTICS WHERE TABLE_SCHEMA='{schema}'
        ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX;
        """,
        "检查库结构",
    )
    data_queries = ["SET SESSION time_zone='+00:00';", "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;"]
    for table in LEGACY_TABLES:
        fields = ",".join(mysql_identifier(row[2]) for row in metadata if row[:2] == ("COLUMN", table))
        if not fields:
            raise PreparationError(f"{table} 缺少列定义。")
        row_hash = f"SHA2(JSON_ARRAY({fields}),256)"
        data_queries.append(
            f"SELECT '{table}',COUNT(*),"
            f"BIT_XOR(CAST(CONV(LEFT({row_hash},16),16,10) AS UNSIGNED)),"
            f"COALESCE(SUM(CAST(CONV(SUBSTR({row_hash},17,16),16,10) AS UNSIGNED)),0)"
            f" FROM {scope}.{mysql_identifier(table)};"
        )
    data_queries.append("COMMIT;")
    result = admin_query("\n".join(data_queries), "计算表内容指纹")
    counts = [(table, int(size), int(xor), checksum) for table, size, xor, checksum in result]
    if tuple(item[0] for item in counts) != LEGACY_TABLES:
        raise PreparationError("内容指纹查询没有覆盖全部旧表。")
    return {
        "tables": {table: count for table, count, *_ in counts},
        "structure_sha256": hashlib.sha256(json.dumps([table_rows, metadata]).encode()).hexdigest(),
        "content_sha256": hashlib.sha256(json.dumps(counts).encode()).hexdigest(),
    }


QUOTED_VALUE = re.compile(rb"'(?:[^'\\]|\\.|'')*'")
CREATE_TABLE = re.compile(rb"CREATE TABLE `([A-Za-z_0-9]+)` \(\s*$", re.I)
INSERT = re.compile(rb"INSERT INTO `([A-Za-z_0-9]+)` VALUES\s*\(", re.I)
VERSION_SET = re.compile(rb"/\*!\d+\s+SET\s+(?:SESSION\s+)?[@A-Z_\s,=().+'\-0-9:]*\*/;\s*$", re.I)


def verify_dump_targets(path: Path) -> dict:
    """Inspect the narrowly generated mysqldump syntax before any restore."""
    tables = set()
    inserts = set()
    in_create = False
    with path.open("rb") as dump:
        for number, raw in enumerate(dump, 1):
            line = raw.strip()
            if not line or line == b"--" or line.startswith(b"-- "):
                continue
            normalized = QUOTED_VALUE.sub(b"''", line)
            if in_create:
                if re.match(rb"^\)\s+ENGINE=InnoDB\b", normalized, re.I) and normalized.count(b";") == 1:
                    in_create = False
                    continue
                if (normalized.startswith((b"`", b"PRIMARY KEY", b"KEY", b"UNIQUE KEY"))
                        and b";" not in normalized
                        and not re.search(rb"`\s*\.\s*`|\bREFERENCES\b", normalized, re.I)):
                    continue
            elif (match := CREATE_TABLE.fullmatch(line)) is not None:
                table = match[1].decode("ascii")
                if table in LEGACY_TABLES and table not in tables:
                    tables.add(table)
                    in_create = True
                    continue
            elif (match := INSERT.match(normalized)) is not None:
                table = match[1].decode("ascii")
                if table in tables and normalized.endswith(b");") and normalized.count(b";") == 1:
                    inserts.add(table)
                    continue
            elif VERSION_SET.fullmatch(normalized) and not re.search(rb"\bGLOBAL\b|\bPERSIST\b", normalized, re.I):
                continue
            raise PreparationError(f"备份文件第 {number} 行未通过恢复目标检查。未执行恢复。")
    if in_create or tables != set(LEGACY_TABLES) or inserts != set(LEGACY_TABLES):
        raise PreparationError("备份未包含 11 张旧表的结构与数据。")
    return {"unqualified_tables": sorted(tables), "tables_with_insert_statements": sorted(inserts)}


def backup_and_restore():
    started = monotonic()
    old = database_fingerprint(LEGACY_SCHEMA)
    backup_dir = DATA / "backup" / f"phase02b-{datetime.now(BEIJING):%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
    prepare_private_dir(backup_dir)
    dump = backup_dir / "taobao_data.sql"
    print("正在以只读一致性快照导出 11 张旧表。", flush=True)
    run_mysql(
        "mysqldump.exe",
        [
            "--single-transaction", "--quick", "--skip-lock-tables", "--skip-add-locks",
            "--skip-add-drop-table", "--skip-disable-keys", "--skip-comments",
            "--skip-triggers", "--no-tablespaces", "--set-gtid-purged=OFF", "--hex-blob",
            f"--result-file={dump}", LEGACY_SCHEMA,
        ],
        step="导出结构和数据",
    )
    checksum = sha256_file(dump)
    inspected = verify_dump_targets(dump)
    (backup_dir / "taobao_data.sql.sha256").write_text(f"{checksum}  taobao_data.sql\n", encoding="ascii")
    restore = f"phase02b_restore_{uuid4().hex[:12]}"
    collation = admin_query(
        "SELECT DEFAULT_CHARACTER_SET_NAME,DEFAULT_COLLATION_NAME "
        "FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='taobao_data';",
        "检查旧库字符集",
    )[0]
    restore_ref = mysql_identifier(restore)
    admin_query(
        f"CREATE DATABASE {restore_ref} CHARACTER SET {mysql_identifier(collation[0])} "
        f"COLLATE {mysql_identifier(collation[1])};", "建立独立恢复库",
    )
    print(f"备份目标检查通过，正在恢复到 {restore}。", flush=True)
    if sha256_file(dump) != checksum:
        raise PreparationError("备份校验值发生变化，已停止恢复。")
    run_mysql(
        "mysql.exe",
        ["--batch", "--binary-mode=1", "--local-infile=0", f"--database={restore}"],
        source_file=dump,
        step="恢复备份到独立库",
    )
    restored = database_fingerprint(restore)
    original_after = database_fingerprint(LEGACY_SCHEMA)
    if restored != old or original_after != old:
        raise PreparationError(f"实际恢复库 {restore} 或旧库的核对结果不同，未通过验收。")

    report = {
        "status": "restore_verified",
        "backup_sha256": checksum,
        "backup_bytes": dump.stat().st_size,
        "restore_schema_retained": restore,
        "old_database_matches_phase01_content": old["content_sha256"] == PHASE01_CONTENT_HASH,
        "original_before_and_after": old,
        "restore_check": restored,
        "dump_target_check": inspected,
        "elapsed_seconds": round(monotonic() - started, 3),
    }
    report_path = backup_dir / "restore-verification.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"report_path": str(report_path), **report}, ensure_ascii=False, indent=2))
