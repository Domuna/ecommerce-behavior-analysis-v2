"""Provision only the v2 schema after an authenticated restore verification."""

import ipaddress
import json
from pathlib import Path

from ..config import ConfigError, DatabaseConfig, DatabaseRole, load_db_config
from .local import DATA, LOADER, READER, ROOT, V2_SCHEMA, PreparationError, admin_query, sha256_file

HOST = "localhost"
GRANTS = {
    LOADER: {"sample_event": {"INSERT", "SELECT"}, "snapshot_load": {"INSERT", "SELECT", "UPDATE"}},
    READER: {"sample_event": {"SELECT"}, "snapshot_load": {"SELECT"}},
}
PRIMARY_KEY = ("snapshot_id", "user_id", "event_time_utc", "item_id", "category_id", "behavior_type")


def project_config(role: DatabaseRole, env_file: Path) -> DatabaseConfig:
    try:
        config = load_db_config(role, env_file)
    except ConfigError as error:
        raise PreparationError(str(error)) from error
    try:
        loopback = config.host.lower() == "localhost" or ipaddress.ip_address(config.host).is_loopback
    except ValueError:
        loopback = False
    if not loopback or config.port != 3306 or config.schema != V2_SCHEMA:
        raise PreparationError("Phase 02B 仅访问本机回环 TCP 3306 的 taobao_behavior_v2。")
    if config.user != (LOADER if role == "loader" else READER):
        raise PreparationError("本地配置中的新版账号与专用角色不一致。")
    return config


def verify_restore_gate(report_path: Path):
    report_path = report_path.resolve(strict=True)
    if report_path.name != "restore-verification.json" or report_path.parent.parent != (DATA / "backup").resolve():
        raise PreparationError("指定 Phase 02B 私有备份目录中的真实恢复报告。")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    artifact = report_path.with_name("taobao_data.sql")
    if (report.get("status") != "restore_verified"
            or report.get("original_before_and_after") != report.get("restore_check")
            or sha256_file(artifact) != report.get("backup_sha256")):
        raise PreparationError("备份校验或恢复对账未通过。")
    restore_schema = report["restore_schema_retained"]
    if not restore_schema.startswith("phase02b_restore_") or not restore_schema.removeprefix(
        "phase02b_restore_"
    ).isalnum():
        raise PreparationError("恢复库名称不属于本阶段。")
    if admin_query(
        f"SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='{restore_schema}';",
        "核对恢复库仍然存在",
    ) != [("11",)]:
        raise PreparationError("未找到已验证的 11 张恢复表。")


def _sql_string(secret: str) -> str:
    return "'" + secret.replace("\\", "\\\\").replace("'", "''") + "'"


def _check_schema():
    columns = admin_query(
        f"SELECT TABLE_NAME,COLUMN_NAME,DATA_TYPE,IS_NULLABLE FROM information_schema.COLUMNS "
        f"WHERE TABLE_SCHEMA='{V2_SCHEMA}' ORDER BY TABLE_NAME,ORDINAL_POSITION;",
        "核对新版字段",
    )
    sample_columns = [
        ("snapshot_id", "varchar"), ("user_id", "bigint"), ("item_id", "bigint"),
        ("category_id", "bigint"), ("behavior_type", "enum"), ("event_time_utc", "datetime"),
        ("event_date_bj", "date"), ("event_hour_bj", "tinyint"),
    ]
    expected = [("sample_event", column, typ, "NO") for column, typ in sample_columns] + [
        ("snapshot_load", "snapshot_id", "varchar", "NO"),
        ("snapshot_load", "parquet_sha256", "char", "NO"),
        ("snapshot_load", "content_sha256", "char", "NO"),
        ("snapshot_load", "expected_rows", "int", "NO"),
        ("snapshot_load", "committed_rows", "int", "NO"),
        ("snapshot_load", "status", "enum", "NO"),
        ("snapshot_load", "created_at_utc", "datetime", "NO"),
        ("snapshot_load", "completed_at_utc", "datetime", "YES"),
    ]
    indexes = admin_query(
        f"SELECT INDEX_NAME,COLUMN_NAME,NON_UNIQUE FROM information_schema.STATISTICS "
        f"WHERE TABLE_SCHEMA='{V2_SCHEMA}' AND TABLE_NAME='sample_event' ORDER BY INDEX_NAME,SEQ_IN_INDEX;",
        "核对事件唯一键",
    )
    charset = admin_query(
        f"SELECT DEFAULT_CHARACTER_SET_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='{V2_SCHEMA}';",
        "核对新版字符集",
    )
    if columns != expected or tuple(r[1] for r in indexes if r[0] == "PRIMARY" and r[2] == "0") != PRIMARY_KEY:
        raise PreparationError("已存在的新版字段或主键不符合本阶段结构。")
    if charset != [("utf8mb4",)]:
        raise PreparationError("新版库默认字符集应为 utf8mb4。")
    if tuple(r[1] for r in indexes if r[0] == "ix_sample_date_behavior" and r[2] == "1") != (
        "snapshot_id", "event_date_bj", "behavior_type",
    ):
        raise PreparationError("日级分析索引结构不符合本阶段定义。")
    foreign_keys = admin_query(
        f"SELECT TABLE_NAME,REFERENCED_TABLE_SCHEMA,REFERENCED_TABLE_NAME "
        f"FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA='{V2_SCHEMA}' "
        f"AND REFERENCED_TABLE_NAME IS NOT NULL;",
        "核对新版库的引用范围",
    )
    if foreign_keys != [("sample_event", V2_SCHEMA, "snapshot_load")]:
        raise PreparationError("样本外键的目标不符合数据库隔离规则。")


def provision_schema(backup_report: Path):
    verify_restore_gate(backup_report)
    existing_tables = admin_query(
        f"SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='{V2_SCHEMA}';",
        "检查目标库是否已有其他对象",
    )
    if any(table[0] not in {"sample_event", "snapshot_load"} for table in existing_tables):
        raise PreparationError("新版库名已被其他对象使用。")
    sql = (ROOT / "sql" / "phase02b_schema.sql").read_text(encoding="utf-8")
    admin_query(sql, "建立新版表")
    _check_schema()


def provision_database(backup_report: Path, env_file: Path):
    accounts = {role: project_config(role, env_file) for role in ("loader", "reader")}
    if accounts["loader"].password == accounts["reader"].password:
        raise PreparationError("两个应用角色必须使用不同密码。")
    if admin_query("SELECT @@global.log_raw;", "检查 MySQL 密码日志保护") != [("0",)]:
        raise PreparationError("MySQL 当前启用了原语句日志，未提交包含密码的账号创建语句。")
    provision_schema(backup_report)

    from .sample import connect_application

    for role, config in accounts.items():
        acct = f"'{config.user}'@'{HOST}'"
        found = admin_query(
            f"SELECT Host FROM mysql.user WHERE User='{config.user}';", "检查专用账号是否已存在",
        )
        if found:
            if found != [(HOST,)]:
                raise PreparationError("专用账号名称已存在其他 Host 范围。")
            with connect_application(role, env_file, select_database=False) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT CURRENT_USER()")
                    if cursor.fetchone()[0] != f"{config.user}@{HOST}":
                        raise PreparationError("本地认证账号与授权对象不一致。")
        else:
            admin_query(
                f"SET SESSION sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION';"
                f"CREATE USER {acct} IDENTIFIED BY {_sql_string(config.password)};",
                "创建本机专用账号",
            )
        manual_grants = admin_query(f"SHOW GRANTS FOR {acct};", "检查待授权账号的当前权限")
        allowed_targets = {f"`{V2_SCHEMA}`.`{table}`": rights for table, rights in GRANTS[config.user].items()}
        for (grant,) in manual_grants:
            if grant.startswith("GRANT USAGE ON *.* TO ") and " WITH " not in grant:
                continue
            rights, separator, remainder = grant.removeprefix("GRANT ").partition(" ON ")
            target = remainder.partition(" TO ")[0]
            if (not separator or target not in allowed_targets
                    or not {item.strip() for item in rights.split(",")} <= allowed_targets[target]
                    or " WITH " in grant):
                raise PreparationError("专用账号已有超出本阶段设计的权限，未自动调整。")
        for table, rights in GRANTS[config.user].items():
            admin_query(
                f"GRANT {', '.join(sorted(rights))} ON `{V2_SCHEMA}`.`{table}` TO {acct};",
                "授予最小表权限",
            )
        with connect_application(role, env_file) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT CURRENT_USER(), DATABASE()")
            if cursor.fetchone() != (f"{config.user}@{HOST}", V2_SCHEMA):
                raise PreparationError("专用账号连接目标核验失败。")
    print("新版 utf8mb4 数据库及两个本机专用账号已核验。样本装载使用 loader 连接。")
