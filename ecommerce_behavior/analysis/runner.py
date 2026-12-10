"""Bind the accepted snapshot, run read-only queries, and save aggregate evidence."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from time import monotonic

import pymysql

from ..data_prep.rules import END, START
from ..db_prep.local import DATA, ROOT
from ..db_prep.sample import (
    CONTENT_SHA, EXPECTED_ROWS, SNAPSHOT_ID, _verify_content, _verify_stats, accepted_parquet,
    connect_application,
)

SQL_DIR = ROOT / "sql" / "phase03"
OUTPUT = DATA / "v2" / "phase03" / SNAPSHOT_ID
SAMPLE_SCOPE = "stable_5pct_user_sample_valid_window_deduplicated"
PARAMS = {
    "snapshot_id": SNAPSHOT_ID, "start_date": START.date().isoformat(), "end_date": END.date().isoformat(),
    "category_pv_min": 100, "category_uv_min": 50, "item_pv_min": 20, "item_uv_min": 10,
    "anomaly_pv_min": 5000, "anomaly_uv_min": 1000, "anomaly_fraction": "0.50",
}
QUERIES = tuple(sorted(path.stem for path in SQL_DIR.glob("[0-9]*.sql")))


def compose(name: str, prefix: str = "") -> str:
    scope = (SQL_DIR / "_scope.sql").read_text(encoding="utf-8")
    module = (SQL_DIR / f"{name}.sql").read_text(encoding="utf-8")
    return f"WITH RECURSIVE {prefix}{scope}\n{module}"


def prepare_session(cursor):
    cursor.execute("SET SESSION div_precision_increment=10")
    cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")


def assert_complete(cursor) -> tuple:
    cursor.execute(
        "SELECT status,expected_rows,committed_rows,content_sha256 FROM snapshot_load WHERE snapshot_id=%s",
        (SNAPSHOT_ID,),
    )
    ledger = cursor.fetchone()
    if ledger != ("complete", EXPECTED_ROWS, EXPECTED_ROWS, CONTENT_SHA):
        raise ValueError("完成快照的账本、行数或内容指纹与验收基线不同。")
    return ledger


def save_json(path: Path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def _save_csv(path: Path, fields: list[str], rows: list[tuple]):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def export_full_reference() -> dict:
    base = DATA / "v2" / SNAPSHOT_ID
    reference = json.loads((base / "full_summary.json").read_text(encoding="utf-8"))
    comparison = json.loads((base / "distribution_comparison.json").read_text(encoding="utf-8"))
    window = {"date_bj": None, "events": reference["event_count"], "active_users": reference["active_user_count"],
              "events_by_behavior": reference["events_by_behavior"]}
    rows = []
    for item in [*reference["daily"], window]:
        active = item["active_users"]
        rows.append({
            "scope": reference["scope"], "grain": "day" if item["date_bj"] else "window",
            "day_bj": item["date_bj"], "events_total": item["events"], **item["events_by_behavior"],
            "browser_uv": None, "active_uv": active, "dau": active if item["date_bj"] else None,
            "pv_per_browser": None, "pv_per_active_user": item["events_by_behavior"]["pv"] / active if active else None,
        })
    cats = comparison["categories"]["rows"]
    uncovered = [x for x in cats if not x["sample_count"]]
    coverage = {
        "full_scope": reference["scope"], "sample_scope": SAMPLE_SCOPE,
        "full_categories": len(cats), "sample_categories": len(cats) - len(uncovered),
        "uncovered_categories": len(uncovered),
        "full_events_in_uncovered_categories": sum(x["full_count"] for x in uncovered),
        "maximum_full_events_in_an_uncovered_category": max((x["full_count"] for x in uncovered), default=0),
    }
    counts = reference["events_by_behavior"]
    conversion = {
        "scope": reference["scope"], "grain": "window", "pv": counts["pv"], "buy": counts["buy"],
        "intent": counts["cart"] + counts["fav"],
        "buy_event_ratio": counts["buy"] / counts["pv"] if counts["pv"] else None,
        "intent_event_ratio": (counts["cart"] + counts["fav"]) / counts["pv"] if counts["pv"] else None,
        "browser_buyer_uv": None, "overlap_purchase_rate": None,
    }
    _save_csv(OUTPUT / "full_traffic.csv", list(rows[0]), [tuple(row.values()) for row in rows])
    save_json(OUTPUT / "full_conversion.json", conversion)
    save_json(OUTPUT / "category_coverage.json", coverage)
    return coverage


def run_queries(names: list[str]):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with connect_application("reader", read_timeout=900) as db, db.cursor() as cursor:
        prepare_session(cursor)
        ledger = assert_complete(cursor)
        cursor.execute("SELECT VERSION(),CURRENT_USER(),@@session.time_zone")
        server, role, timezone = cursor.fetchone()
        save_json(OUTPUT / "run_config.json", {
            "parameters": PARAMS, "sample_scope": SAMPLE_SCOPE, "ledger": ledger,
            "mysql": server, "auth_account": role, "session_time_zone": timezone, "session_div_precision_increment": 10,
        })
        for name in names:
            sql = compose(name)
            cursor.execute("EXPLAIN FORMAT=JSON " + sql, PARAMS)
            plan = json.loads(cursor.fetchone()[0])
            save_json(OUTPUT / f"{name}.explain.json", plan)
            started = monotonic()
            cursor.execute(sql, PARAMS)
            rows = cursor.fetchall()
            seconds = round(monotonic() - started, 3)
            fields = [column[0] for column in cursor.description]
            _save_csv(
                OUTPUT / f"{name}.csv", ["snapshot_id", "scope", *fields],
                [(SNAPSHOT_ID, SAMPLE_SCOPE, *row) for row in rows],
            )
            save_json(OUTPUT / f"{name}.timing.json", {
                "seconds": seconds, "returned_rows": len(rows), "sql_sha256": sha256(sql.encode()).hexdigest(),
            })
            if name == "11_anomaly":
                scored = [dict(zip(fields, row, strict=True)) for row in rows]
                save_json(OUTPUT / "anomaly_candidates.json", {
                    "scope": SAMPLE_SCOPE, "snapshot_id": SNAPSHOT_ID,
                    "start_date_bj": PARAMS["start_date"], "end_date_bj_exclusive": PARAMS["end_date"],
                    "denominator": "distinct users with any behavior in the category",
                    "baseline": "median buyer share of eligible categories, unweighted",
                    "thresholds": {k: v for k, v in PARAMS.items() if k.startswith("anomaly_")},
                    "baseline_categories": len(scored),
                    "baseline_median": scored[0]["baseline_median"] if scored else None,
                    "candidates": [row for row in scored if row["is_candidate"]],
                })
            print(f"{name}: {len(rows):,} rows in {seconds:.3f}s", flush=True)
        db.rollback()
    export_full_reference()


def verify_fact():
    started = monotonic()
    with connect_application("reader", read_timeout=900) as db, db.cursor() as cursor:
        prepare_session(cursor)
        assert_complete(cursor)
        stats = _verify_stats(db, accepted_parquet())
        fingerprint = _verify_content(db)
        db.rollback()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    evidence = {
        "status": "passed", "snapshot_id": SNAPSHOT_ID, "stats": stats,
        "phase02b_content_sha256": CONTENT_SHA, "verified_content_sha256": fingerprint,
        "elapsed_seconds": round(monotonic() - started, 3),
    }
    save_json(OUTPUT / "fact_integrity.json", evidence)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="Phase 03 read-only metric SQL")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--only", nargs="+", choices=QUERIES, help="rerun selected aggregates")
    mode.add_argument("--synthetic", action="store_true", help="run the small hand-checked SQL fixture")
    mode.add_argument("--verify-fact", action="store_true", help="recheck the complete MySQL sample against Phase 02B")
    args = parser.parse_args()
    if args.synthetic:
        from .synthetic import run_fixture

        OUTPUT.mkdir(parents=True, exist_ok=True)
        run_fixture()
    elif args.verify_fact:
        verify_fact()
    else:
        run_queries(args.only or list(QUERIES))


if __name__ == "__main__":
    try:
        main()
    except pymysql.MySQLError as exc:
        print(f"MySQL SQL execution failed: {exc.args[0]} {exc.args[1]}")
        raise SystemExit(1) from None
