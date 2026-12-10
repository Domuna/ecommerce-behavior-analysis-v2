"""Offline commands for the 2.0 project."""

import argparse
import sys
from importlib import import_module, metadata
from pathlib import Path
from zipfile import BadZipFile


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="电商行为分析 2.0 工程基线")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="离线检查 Python 与依赖")
    config_check = commands.add_parser("check-db-config", help="仅检查本地配置")
    config_check.add_argument("role", choices=("loader", "reader"))
    config_check.add_argument("--env-file", type=Path, help="指定本地环境变量文件")
    data_prep = commands.add_parser("prepare-data", help="运行 Phase 02 离线数据处理")
    data_root = Path(__file__).resolve().parents[1] / "data"
    data_prep.add_argument("--archive", type=Path, default=data_root / "raw" / "UserBehavior.csv.zip")
    data_prep.add_argument("--output-dir", type=Path, default=data_root / "v2")
    data_prep.add_argument("--work-dir", type=Path, default=data_root / "work")
    data_prep.add_argument("--block-mib", type=int, default=8)
    args = parser.parse_args(argv)

    if args.command == "prepare-data":
        import json

        from .data_prep.pipeline import prepare_snapshot

        try:
            result = prepare_snapshot(
                args.archive, args.output_dir, args.work_dir, args.block_mib * 1024 * 1024,
                progress=lambda message: print(message, file=sys.stderr, flush=True),
            )
        except (OSError, ValueError, BadZipFile) as error:
            print(f"数据准备失败。{error}", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.command == "doctor":
        dependencies = (
            ("pandas", "pandas"),
            ("numpy", "numpy"),
            ("pyarrow", "pyarrow"),
            ("SQLAlchemy", "sqlalchemy"),
            ("PyMySQL", "pymysql"),
            ("cryptography", "cryptography"),
            ("openai", "openai"),
            ("python-dotenv", "dotenv"),
        )
        print(f"Python {sys.version.split()[0]} · {sys.executable}")
        failed = []
        for distribution, module in dependencies:
            try:
                import_module(module)
                print(f"{distribution} {metadata.version(distribution)}")
            except ImportError as error:
                failed.append(distribution)
                print(f"{distribution} 加载失败（{type(error).__name__}）", file=sys.stderr)
        if failed:
            print("请使用当前解释器安装 requirements.txt。", file=sys.stderr)
            return 1
        print("离线检查通过。")
        return 0

    from .config import ConfigError, PROJECT_ENV, load_db_config

    try:
        config = load_db_config(args.role, args.env_file or PROJECT_ENV)
    except (ConfigError, OSError, UnicodeError) as error:
        message = str(error) if isinstance(error, ConfigError) else "无法读取本地配置文件。"
        print(message, file=sys.stderr)
        return 2
    print(f"{args.role} 配置校验通过，目标库为 {config.schema}。未连接数据库。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
