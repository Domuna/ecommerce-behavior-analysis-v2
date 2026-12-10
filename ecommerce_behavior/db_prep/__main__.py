"""Explicit local entry points for Phase 02B."""

import argparse
import sys
from pathlib import Path

from .local import PRIVATE_ENV, PreparationError, setup_credentials


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 02B 本机数据库准备")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("credentials", help="在交互式本机终端设置两个专用账号的密码")
    commands.add_parser("backup-restore", help="备份旧库并验证独立恢复库")
    provision = commands.add_parser("provision", help="在恢复验证后建立新版库与专用账号")
    provision.add_argument("backup_report", type=Path)
    provision.add_argument("--env-file", type=Path, default=PRIVATE_ENV)
    provision.add_argument("--schema-only", action="store_true", help="仅建立新版结构，延后专用账号")
    load = commands.add_parser("load", help="向独立新版库装载已验收的样本")
    load.add_argument("--env-file", type=Path, default=PRIVATE_ENV)
    load.add_argument("--batch-limit", type=int, help="提交指定数量的批次后暂停，后续可续跑")
    verify = commands.add_parser("verify", help="只读核对新版样本与数据库权限")
    verify.add_argument("--env-file", type=Path, default=PRIVATE_ENV)
    args = parser.parse_args(argv)
    try:
        if args.command == "credentials":
            setup_credentials()
        elif args.command == "backup-restore":
            from .legacy import backup_and_restore

            backup_and_restore()
        elif args.command == "provision":
            from .provision import provision_database, provision_schema

            if args.schema_only:
                provision_schema(args.backup_report)
                print("新版 utf8mb4 库及两张表已核验。")
            else:
                provision_database(args.backup_report, args.env_file)
        elif args.command == "load":
            from .sample import load_snapshot

            load_snapshot(args.env_file, batch_limit=args.batch_limit)
        else:
            from .sample import verify_snapshot

            verify_snapshot(args.env_file)
    except PreparationError as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("本机操作已中断。", file=sys.stderr)
        return 130
    except Exception as error:
        # Avoid echoing SQL, credentials, or private data from a driver error.
        code = error.args[0] if error.args and isinstance(error.args[0], int) else None
        print(f"数据库准备失败（{type(error).__name__}{f'，代码 {code}' if code is not None else ''}）。",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
