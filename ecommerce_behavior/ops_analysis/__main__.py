"""Run Phase 05 locally. The only outbound mode accepts built-in synthetic data."""

import argparse
import sys
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp
from time import monotonic
from zoneinfo import ZoneInfo

import pymysql

from ..config import ConfigError
from ..db_prep.local import DATA, PreparationError
from .contract import PROMPT_VERSION, expand, mock
from .report import markdown
from .service import (
    MAX_CALLS, MAX_OUTPUT_TOKENS, CallBudget, Reply, analyze, api_key, complete, model_name, provider, write_json,
)
from .sources import BASELINE, DEFAULT_EXPORT, DENOMINATOR, Evidence, load_export, read_database, synthetic

OUTPUT = DATA / "v2" / "phase05"


def run(evidence: Evidence, *, mode: str, model: str, limit: int, max_calls: int, invoke=None, root: Path = OUTPUT):
    started = monotonic()
    if mode == "deepseek" and evidence != synthetic():
        raise ValueError("联网模式只允许内置的合成聚合样例。")
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(ZoneInfo("Asia/Shanghai"))
    destination = Path(mkdtemp(prefix=f"{evidence.origin}-{mode}-{stamp:%Y%m%dT%H%M%S}-", dir=root))
    budget = CallBudget(max_calls)
    selected = evidence.selected(limit)
    data = {
        "origin": evidence.origin, "snapshot_id": evidence.snapshot_id, "scope": evidence.scope,
        "start_date_bj": evidence.start, "end_date_bj_exclusive": evidence.end,
        "denominator": DENOMINATOR, "baseline": BASELINE, "comparison": evidence.comparison,
        "candidate_count": len(evidence.candidates),
        "pool_availability": "all_rows" if evidence.pool is not None else "summary_only",
        "source_read_seconds": evidence.read_seconds, "sql_sha256": evidence.sql_sha256,
        "selection": "lowest buyer share, highest PV among remaining candidates, then ascending buyer share",
    }
    results = []
    for index, row in enumerate(selected, 1):
        alias = f"C{index:02d}"
        context = evidence.model_context(row, alias)
        callback = invoke
        if mode == "mock":
            callback = lambda _request, sample=context: Reply(mock(sample), "stop", None)
        outcome = analyze(context, mode=mode, model=model, cache_dir=root/"cache", invoke=callback, budget=budget)
        analysis = expand(outcome.result) if outcome.result else None
        if analysis:
            for fact in analysis["verified_facts"]:
                group = "comparison" if fact["metric"] in evidence.comparison else "candidate_metrics"
                fact["evidence_field"] = f"{group}.{fact['metric']}"
        reason = ("购买用户比率最低", "剩余候选中 PV 最高", "其余候选中购买用户比率最低")[index - 1]
        results.append({
            "candidate_ref": alias, "category_id": row.category_id, "selection_reason": reason,
            "candidate_metrics": row.aggregate(), "comparison": evidence.comparison,
            "status": outcome.status, "attempts": outcome.attempts, "analysis": analysis,
        })
    successes = sum(row["analysis"] is not None for row in results)
    status = "no_candidates" if not results else ("complete" if successes == len(results) else ("partial" if successes else "failed"))
    report = {
        "schema_version": "1.0", "prompt_version": PROMPT_VERSION, "mode": mode, "model": model,
        "timestamp_bj": stamp.isoformat(), "data": data, "status": status, "api_calls": budget.used,
        "api_call_limit": max_calls, "output_token_limit": MAX_OUTPUT_TOKENS if mode == "deepseek" else None,
        "elapsed_seconds": round(monotonic() - started, 4), "results": results,
    }
    rows = evidence.pool if evidence.pool is not None else evidence.candidates
    write_json(destination/"evidence_pool.json", {
        "data": data,
        "rows": [{"category_id": row.category_id, "is_candidate": row.is_candidate, **row.aggregate()} for row in rows],
    })
    (destination/"report.md").write_text(markdown(report), encoding="utf-8")
    write_json(destination/"report.json", report)
    return destination, report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="基于 Phase 03 聚合证据的运营诊断")
    parser.add_argument("--source", choices=("export", "database", "synthetic"), default="export")
    parser.add_argument("--input", type=Path, help="候选导出 JSON 路径，默认使用 Phase 03 导出")
    parser.add_argument("--pool", type=Path, help="可选的完整比较池 CSV，默认读取同目录的 11_anomaly.csv")
    parser.add_argument("--mode", choices=("mock", "deepseek"), default="mock")
    parser.add_argument("--limit", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--model", help="DeepSeek 模型标识，也可设置本地 DEEPSEEK_MODEL")
    parser.add_argument("--max-calls", type=int, choices=range(MAX_CALLS + 1), default=MAX_CALLS)
    parser.add_argument("--approve-synthetic", action="store_true", help="已明确批准合成输入与调用预算")
    args = parser.parse_args(argv)
    if args.source != "export" and (args.input is not None or args.pool is not None):
        parser.error("--input 与 --pool 仅用于 export 数据源。")
    if args.mode == "deepseek" and (args.source != "synthetic" or not args.approve_synthetic or args.limit > 2):
        parser.error("DeepSeek 只接受内置合成输入，需显式授权，最多选择两个候选。")
    try:
        if args.source == "export":
            path = args.input or DEFAULT_EXPORT
            companion = path.with_name("11_anomaly.csv")
            evidence = load_export(path, args.pool or (companion if companion.is_file() else None))
        elif args.source == "database":
            evidence = read_database()
        else:
            evidence = synthetic()
        options = {"mode": args.mode, "limit": args.limit, "max_calls": args.max_calls if args.mode == "deepseek" else 0}
        if args.mode == "deepseek":
            model = model_name(args.model)
            if args.max_calls and evidence.candidates:
                with provider(api_key()) as client:
                    destination, result = run(evidence, model=model, invoke=lambda request: complete(client, model, request), **options)
            else:
                destination, result = run(evidence, model=model, **options)
        else:
            destination, result = run(evidence, model="local-mock-v1", **options)
    except ConfigError:
        print("数据库 reader 配置未通过检查。", file=sys.stderr)
        return 2
    except pymysql.MySQLError:
        print("未能完成本机 reader 只读查询。", file=sys.stderr)
        return 2
    except (KeyError, TypeError, OSError, PreparationError, ValueError) as err:
        message = str(err) if type(err) is ValueError and str(err).startswith(("请用 ", "缺少 DEEPSEEK_")) else "输入、账本或本地输出校验失败。"
        print(message, file=sys.stderr)
        return 2
    print(f"{result['mode']} / {result['status']} / API 请求 {result['api_calls']} 次 / {destination.name}")
    return 0 if result["status"] in ("complete", "no_candidates") else 1


if __name__ == "__main__":
    raise SystemExit(main())
