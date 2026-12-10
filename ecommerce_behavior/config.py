"""Read local settings without modifying the process environment."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values

DatabaseRole = Literal["loader", "reader"]
PROJECT_ENV = Path(__file__).resolve().parents[1] / ".env"
PROTECTED_SCHEMAS = {
    "taobao_data",
    "information_schema",
    "mysql",
    "performance_schema",
    "sys",
}


class ConfigError(ValueError):
    """Local configuration does not define a usable project connection."""


@dataclass(frozen=True)
class DatabaseConfig:
    host: str
    port: int
    schema: str
    user: str
    password: str = field(repr=False)


def load_db_config(role: DatabaseRole, env_path: Path = PROJECT_ENV) -> DatabaseConfig:
    if role not in ("loader", "reader"):
        raise ConfigError("数据库角色须为 loader 或 reader。")

    values = dict(dotenv_values(env_path, interpolate=False))
    values.update(os.environ)
    prefix = f"V2_{role.upper()}_DB_"
    user_key, password_key = f"{prefix}USER", f"{prefix}PASSWORD"
    user = (values.get(user_key) or "").strip()
    password = values.get(password_key) or ""
    missing = [key for key, value in ((user_key, user), (password_key, password)) if not value.strip()]
    if missing:
        raise ConfigError(f"缺少数据库配置 {', '.join(missing)}。请在本机环境变量或 .env 中填写。")

    if user.casefold() == "root":
        raise ConfigError(f"{user_key} 请使用新版库的专用账号。")

    host = (values.get("V2_DB_HOST", "127.0.0.1") or "").strip()
    if not host:
        raise ConfigError("V2_DB_HOST 不能为空。")

    raw_port = values.get("V2_DB_PORT", "3306") or ""
    if not re.fullmatch(r"[0-9]{1,5}", raw_port) or not 1 <= int(raw_port) <= 65535:
        raise ConfigError("V2_DB_PORT 须为 1–65535 的端口号。")

    schema = (values.get("V2_DB_SCHEMA", "taobao_behavior_v2") or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", schema):
        raise ConfigError("V2_DB_SCHEMA 须为有效的新版数据库名。")
    if schema.casefold() in PROTECTED_SCHEMAS:
        raise ConfigError("V2_DB_SCHEMA 须指向独立的新版数据库。")

    return DatabaseConfig(host, int(raw_port), schema, user, password)
