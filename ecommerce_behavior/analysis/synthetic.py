"""Run manual expected results against the same MySQL statements as production."""

from datetime import datetime, timedelta
from math import isclose

import pymysql

from ..db_prep.sample import connect_application
from .runner import OUTPUT, PARAMS, QUERIES, compose, prepare_session, save_json

# Beijing timestamps. Include a same-second buy, a cross-item buy, two buys
# at the same second, an action at precisely 24h, and a right-censored entry.
FIXTURE = (
    (1,100,10,"pv","11-25 00:00"),(1,100,10,"cart","11-25 00:01"),
    (1,100,10,"buy","11-25 00:02"),(1,101,10,"buy","11-25 00:02"),
    (1,100,10,"buy","11-26 00:10"),(1,100,10,"fav","11-28 00:00"),
    (2,100,10,"pv","11-25 01:00"),(2,100,10,"buy","11-25 01:00"),
    (2,102,10,"buy","11-25 02:00"),(2,100,10,"pv","11-26 02:00"),
    (3,200,20,"pv","11-25 10:00"),(3,200,20,"buy","11-25 10:10"),
    (3,200,20,"fav","11-26 12:00"),(3,201,20,"pv","11-28 03:00"),
    (4,200,20,"pv","11-25 12:00"),(4,200,20,"pv","11-25 13:00"),
    (4,200,20,"fav","11-25 14:00"),(4,200,20,"buy","11-25 14:00"),
    (4,200,20,"cart","11-29 09:00"),
    (5,300,30,"pv","12-02 12:00"),(5,300,30,"buy","12-03 12:00"),
    (5,301,30,"pv","12-03 12:00"),(5,301,30,"buy","12-03 13:00"),
    (6,400,40,"pv","11-25 05:00"),(6,400,40,"pv","11-25 06:00"),
    (7,400,40,"fav","11-25 06:00"),(8,500,50,"buy","11-26 09:00"),
)
FIXTURE_NAME = "phase03-synthetic"
FIXTURE_PARAMS = {
    **PARAMS, "snapshot_id": FIXTURE_NAME, "item_pv_min": 1, "item_uv_min": 1,
    "category_pv_min": 2, "category_uv_min": 1, "anomaly_pv_min": 2, "anomaly_uv_min": 1,
}


def _prefix(cursor, data: tuple, state: str) -> str:
    records = []
    for user, item, category, behavior, value in data:
        bj = datetime.fromisoformat("2017-" + value)
        records.append(cursor.mogrify(
            "SELECT %s AS snapshot_id,%s AS user_id,%s AS item_id,%s AS category_id,"
            "%s AS behavior_type,CAST(%s AS DATETIME) AS event_time_utc,"
            "CAST(%s AS DATE) AS event_date_bj,%s AS event_hour_bj",
            (FIXTURE_NAME,user,item,category,behavior,bj-timedelta(hours=8),bj.date(),bj.hour),
        ))
    ledger = cursor.mogrify(
        "SELECT %s AS snapshot_id,%s AS status,%s AS expected_rows,%s AS committed_rows",
        (FIXTURE_NAME,state,len(data),len(data)),
    )
    return f"sample_event AS ({' UNION ALL '.join(records)}),snapshot_load AS ({ledger}),"


def _checks(results: dict) -> dict:
    traffic = next(x for x in results["01_traffic"] if x["grain"]=="window")
    assert (traffic["events_total"], traffic["pv"], traffic["browser_uv"], traffic["active_uv"], traffic["dau"]) == (
        27, 11, 6, 8, None,
    )
    empty_day = next(x for x in results["01_traffic"] if str(x["day_bj"])=="2017-11-27")
    assert empty_day["pv"]==0 and empty_day["pv_per_browser"] is None

    time = results["02_time_profile"]
    assert len(time)==244
    assert sum(x["buy"] for x in time if x["grain"]=="hour")==10
    first_hour = next(x for x in time if x["grain"]=="day_hour" and str(x["day_bj"])=="2017-11-25" and x["hour_bj"]==0)
    assert first_hour["buy"] == 2 and first_hour["pv"] == 1

    conv = results["03_conversion"][0]
    assert (conv["buy"],conv["intent"],conv["browser_buyer_uv"],conv["buyer_uv"]) == (10,6,5,6)
    assert isclose(conv["buy_event_ratio"],10/11) and isclose(conv["overlap_purchase_rate"],5/6)

    path = next(x for x in results["04_ordered_funnel"] if x["grain"]=="window")
    assert (path["anchors_pairs"],path["censored_pairs"],path["entry_pairs"],path["entry_users"]) == (8,1,7,6)
    assert (path["intent_pairs"],path["direct_pairs"],path["strict_pairs"],path["direct_only_users"]) == (2,3,1,2)
    censored = next(x for x in results["04_ordered_funnel"] if str(x["cohort_day_bj"])=="2017-12-03")
    assert censored["entry_pairs"]==0 and censored["strict_pair_rate"] is None

    retention = results["05_retention"]
    first, last = retention[0], retention[-1]
    assert (first["cohort_users"],first["d1_users"],first["d3_users"]) == (6,3,2)
    assert last["d1_users"] is None and last["d3_rate"] is None
    assert retention[2]["d1_users"] == 0 and retention[2]["d1_rate"] is None

    rep = results["06_repurchase"][0]
    assert (rep["buyer_uv"],rep["repeated_event_users"],rep["repeat_day_users"]) == (6,3,1)
    assert (rep["interval_count"],rep["same_second_intervals"],rep["cross_day_intervals"]) == (4,1,1)
    assert rep["cross_day_seconds_sum"] == 86_880

    rf = {x["segment"]:x["buyer_uv"] for x in results["07_rf"]}
    assert rf == {"recent_repeat":1,"recent_single":0,"earlier_repeat":2,"earlier_single":3}

    cats = {x["category_id"]:x for x in results["08_category"]}
    assert len(cats)==5 and cats[50]["active_uv"]==1 and cats[50]["purchase_user_rate"] is None
    assert (cats[10]["pv"],cats[10]["buyer_uv"],cats[10]["active_uv"]) == (3,2,2)
    item = results["09_item"]
    assert [(x["item_id"],x["pv"]) for x in item[:2]] == [(100,3),(200,3)]
    assert [(x["item_id"],x["pv_rank"]) for x in results["10_category_items"] if x["category_id"]==20] == [
        (200,1),(201,2),
    ]
    anomaly = results["11_anomaly"]
    assert len(anomaly)==4 and anomaly[0]["baseline_median"]==1
    assert [x["category_id"] for x in anomaly if x["is_candidate"]] == [40]
    return {
        "fixture_events": len(FIXTURE),
        "traffic": {"events":27,"pv":11,"browser_uv":6,"active_uv":8},
        "time": {"date_hour_rows":216,"first_hour_buy":2,"all_window_buy":10},
        "conversion": {"overlap_purchase":"5/6","buy_event":"10/11"},
        "ordered_funnel": {"entry_pairs":7,"intent_pairs":2,"direct_pairs":3,"strict_pairs":1,"censored_pairs":1},
        "retention": {"first_d1":"3/6","first_d3":"2/6","last_target_days":"NULL"},
        "repurchase": {"repeated_events":"3/6","multiple_days":"1/6","intervals":4,"zero_second_intervals":1},
        "rf": rf, "catalog": {"categories":5,"equal_pv_rank_order":[100,200]},
        "anomaly": {"pool":4,"median":"1.0","candidate_by_fixture_id":40},
    }


def run_fixture():
    with connect_application("reader") as db, db.cursor(pymysql.cursors.DictCursor) as cursor:
        prepare_session(cursor)
        prefix = _prefix(cursor,FIXTURE,"complete")
        results = {}
        for name in QUERIES:
            cursor.execute(compose(name,prefix),FIXTURE_PARAMS)
            results[name] = cursor.fetchall()
        evidence = _checks(results)

        no_browsers = _prefix(cursor,((1,1,1,"buy","11-25 00:01"),),"complete")
        cursor.execute(compose("03_conversion",no_browsers),FIXTURE_PARAMS)
        blank = cursor.fetchone()
        assert blank["buy"]==1 and blank["pv"]==0
        assert blank["buy_event_ratio"] is None and blank["overlap_purchase_rate"] is None
        cursor.execute(compose("04_ordered_funnel",no_browsers),FIXTURE_PARAMS)
        no_anchors = cursor.fetchall()
        assert len(no_anchors)==10
        assert all(row["entry_users"]==0 and row["direct_user_rate"] is None for row in no_anchors)
        cursor.execute(compose("11_anomaly",no_browsers),FIXTURE_PARAMS)
        assert not cursor.fetchall()

        mixed_paths = _prefix(cursor,(
            (1,1,1,"pv","11-25 00:00"),(1,1,1,"buy","11-25 00:02"),
            (1,2,1,"pv","11-25 00:00"),(1,2,1,"cart","11-25 00:01"),(1,2,1,"buy","11-25 00:02"),
        ),"complete")
        cursor.execute(compose("04_ordered_funnel",mixed_paths),FIXTURE_PARAMS)
        window = next(row for row in cursor.fetchall() if row["grain"]=="window")
        assert (window["direct_pairs"],window["strict_pairs"],window["direct_only_pairs"]) == (2,1,1)
        assert (window["direct_users"],window["strict_users"],window["direct_only_users"]) == (1,1,0)

        rf_edges = _prefix(cursor,(
            (1,1,1,"buy","12-01 00:00"),(1,2,1,"buy","12-01 00:00"),
            (2,1,1,"buy","11-30 23:59"),
        ),"complete")
        cursor.execute(compose("07_rf",rf_edges),FIXTURE_PARAMS)
        rf = {row["segment"]:row for row in cursor.fetchall()}
        assert (rf["recent_repeat"]["maximum_r"],rf["recent_repeat"]["minimum_f"]) == (3,2)
        assert (rf["earlier_single"]["minimum_r"],rf["earlier_single"]["maximum_f"]) == (4,1)

        no_buyers = _prefix(cursor,((1,1,1,"pv","11-25 00:01"),(2,2,2,"pv","11-25 00:02")),"complete")
        cursor.execute(compose("11_anomaly",no_buyers),{**FIXTURE_PARAMS,"anomaly_pv_min":1})
        zero_baseline = cursor.fetchall()
        assert len(zero_baseline)==2
        assert all(row["baseline_median"]==0 and row["is_candidate"]==0 for row in zero_baseline)

        incomplete = _prefix(cursor,FIXTURE,"loading")
        for name in QUERIES:
            cursor.execute(compose(name,incomplete),FIXTURE_PARAMS)
            assert not cursor.fetchall(), name
        db.rollback()
    save_json(OUTPUT / "synthetic_validation.json", {
        "status":"passed","checks":evidence,"zero_pv_ratio":"NULL","zero_anchor_rows":len(no_anchors),
        "mixed_paths_direct_only":{"users":0,"pairs":1},
        "rf_boundaries":{"recent_repeat":[3,2],"earlier_single":[4,1]},
        "empty_anomaly_pool":"empty","zero_anomaly_baseline_candidates":0,
        "incomplete_ledger_queries_returning_no_rows":len(QUERIES),
    })
    print(f"{len(QUERIES)} MySQL queries passed hand-counted fixture and incomplete-snapshot guards.")
