"""Local paths, private file handling, and masked administrator authentication."""

import csv
import getpass
import json
import os
import re
import subprocess
import sys
import warnings
from hashlib import file_digest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
CLIENT_BIN = Path(os.environ.get("MYSQL_BIN_DIR", "."))
LOGIN_PATH = "phase02b-admin"
V2_SCHEMA = "taobao_behavior_v2"
LEGACY_SCHEMA = "taobao_data"
LOADER = "eb_v2_loader"
READER = "eb_v2_reader"
PRIVATE_ENV = DATA / "private" / "phase02b.env"


class PreparationError(RuntimeError):
    """A release gate or local database step failed."""


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def mysql_identifier(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", name):
        raise PreparationError("SQL 标识符不符合选定的命名规则。")
    return "`" + name + "`"


def prepare_private_dir(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir()
    if os.name != "nt":
        path.chmod(0o700)
        return
    identity = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"],
        capture_output=True, text=True, errors="replace", check=True,
    ).stdout.strip()
    sid = next(csv.reader([identity]))[-1]
    if not re.fullmatch(r"S-1-(?:\d+-)+\d+", sid):
        raise PreparationError("无法确定本机用户 SID，未写入私有文件。")
    for options in (
        ["/grant:r", f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"],
        ["/inheritance:r"],
    ):
        result = subprocess.run(["icacls.exe", str(path), *options], capture_output=True)
        if result.returncode:
            raise PreparationError("无法收窄指定目录的权限，未写入私有文件。")


def setup_credentials():
    if not sys.stdin.isatty():
        raise PreparationError("请在本机交互式 PowerShell 运行密码设置命令。")
    if PRIVATE_ENV.exists():
        raise PreparationError("专用账号配置已存在，保留原文件。")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        loader = getpass.getpass(f"{LOADER} 的新密码：")
        reader = getpass.getpass(f"{READER} 的新密码：")
    if not loader.strip() or not reader.strip() or loader == reader:
        raise PreparationError("两个专用账号须使用各自的非空密码。")
    if not PRIVATE_ENV.parent.exists():
        prepare_private_dir(PRIVATE_ENV.parent)
    else:
        raise PreparationError("私有目录已存在。请先核对该目录权限后再继续。")
    settings = {
        "V2_DB_HOST": "127.0.0.1",
        "V2_DB_PORT": "3306",
        "V2_DB_SCHEMA": V2_SCHEMA,
        "V2_LOADER_DB_USER": LOADER,
        "V2_LOADER_DB_PASSWORD": loader,
        "V2_READER_DB_USER": READER,
        "V2_READER_DB_PASSWORD": reader,
    }
    with PRIVATE_ENV.open("x", encoding="utf-8") as stream:
        for key, value in settings.items():
            stream.write(f"{key}={json.dumps(value, ensure_ascii=False)}\n")
    print("已保存到本机受限目录 data/private/phase02b.env。")


def run_mysql(
    program: str,
    arguments: list[str],
    *,
    sql: str | None = None,
    source_file: Path | None = None,
    step: str,
) -> str:
    """Use the owner's masked root login without placing a password in argv."""
    command = [
        str(CLIENT_BIN / program),
        "--no-defaults",
        f"--login-path={LOGIN_PATH}",
        "--protocol=TCP",
        "--host=127.0.0.1",
        "--port=3306",
        "--user=root",
        "--default-character-set=utf8mb4",
        *arguments,
    ]
    if source_file is None:
        result = subprocess.run(command, input=sql.encode("utf-8") if sql is not None else b"", capture_output=True)
    else:
        with source_file.open("rb") as stream:
            result = subprocess.run(command, stdin=stream, capture_output=True)
    if result.returncode:
        details = result.stderr.decode("utf-8", errors="replace")
        code = re.search(r"(?i)\b(?:error(?: number)?[: ]+|got error:\s*)(\d{3,5})\b", details)
        suffix = f"MySQL {code[1]}" if code else f"客户端退出码 {result.returncode}"
        raise PreparationError(f"{step}失败（{suffix}）。")
    return result.stdout.decode("utf-8", errors="strict")


def admin_query(sql: str, step: str) -> list[tuple[str, ...]]:
    output = run_mysql(
        "mysql.exe",
        ["--connect-timeout=5", "--batch", "--raw", "--skip-column-names", "--binary-mode=1", "--local-infile=0"],
        sql=sql,
        step=step,
    )
    return [tuple(line.split("\t")) for line in output.splitlines()]
