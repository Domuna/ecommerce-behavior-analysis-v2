"""Independently recalculate Phase 03 aggregates from the accepted Parquet."""

import csv
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from math import isclose
from statistics import median
from time import monotonic

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..data_prep.rules import BEHAVIORS, END, PARTITIONS, START
from ..db_prep.sample import accepted_parquet
from .runner import OUTPUT, PARAMS, SAMPLE_SCOPE, save_json

WINDOW_DAYS = (END.date() - START.date()).days
DAYS = [(START.date() + timedelta(days=i)).isoformat() for i in range(WINDOW_DAYS)]


def _read(name: str) -> list[dict]:
    with (OUTPUT / f"{name}.csv").open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _check(record: dict, expected: dict):
    for key, value in expected.items():
        actual = record[key]
        if value is None:
            assert actual == "", (key, actual, value)
        elif isinstance(value, float):
            assert isclose(float(actual), value, rel_tol=5e-9, abs_tol=5e-10), (key, actual, value)
        elif isinstance(value, int):
            assert Decimal(actual) == value, (key, actual, value)
        else:
            assert actual == value, (key, actual, value)


class Catalogue:
    def __init__(self, keys: list[str]):
        self.keys = keys
        self.events = Counter()
        self.active = Counter()
        self.buyers = Counter()

    def add(self, frame: pd.DataFrame):
        if frame.empty:
            return
        self.events.update(frame.groupby([*self.keys, "behavior_type"]).size().to_dict())
        self.active.update(frame.drop_duplicates([*self.keys, "user_id"]).groupby(self.keys).size().to_dict())
        buys = frame.loc[frame.behavior_type.eq("buy")]
        self.buyers.update(buys.drop_duplicates([*self.keys, "user_id"]).groupby(self.keys).size().to_dict())

    def measures(self, key) -> dict:
        prefix = key if isinstance(key, tuple) else (key,)
        behaviors = {b: self.events[(*prefix,b)] for b in BEHAVIORS}
        return {**behaviors,"events_total":sum(behaviors.values()),
                "active_uv":self.active[key],"buyer_uv":self.buyers[key]}


def _pv_supported_groups(parquet: pq.ParquetFile) -> tuple[set, pd.DataFrame]:
    """Find all item and category-item keys meeting the PV threshold."""
    keys = np.empty(parquet.metadata.num_rows, dtype=[("item_id","<i8"),("category_id","<i8")])
    offset = 0
    for bucket in range(parquet.num_row_groups):
        frame = parquet.read_row_group(bucket, columns=["item_id","category_id","behavior_type"])
        pv = frame.filter(pc.equal(frame["behavior_type"],"pv"))
        end = offset + len(pv)
        for column in keys.dtype.names:
            keys[column][offset:end] = pv[column].to_numpy()
        offset = end
    minimum = PARAMS["item_pv_min"]
    items, counts = np.unique(keys["item_id"][:offset], return_counts=True)
    pairs, pair_counts = np.unique(keys[:offset], return_counts=True)
    return set(items[counts >= minimum]), pd.DataFrame.from_records(pairs[pair_counts >= minimum])


def _ranking(catalogue: Catalogue) -> list[tuple]:
    qualified = sorted(
        (key for key,count in catalogue.active.items() if count >= PARAMS["item_uv_min"]),
        key=lambda key: (
            (key[0], -catalogue.events[(*key,"pv")], key[1])
            if isinstance(key,tuple) else (-catalogue.events[(key,"pv")],key)
        ),
    )
    if len(catalogue.keys) == 1:
        return [(key,rank) for rank,key in enumerate(qualified[:100],1)]
    category_ranks = Counter()
    result = []
    for key in qualified:
        category_ranks[key[0]] += 1
        if category_ranks[key[0]] <= 3:
            result.append((key,category_ranks[key[0]]))
    return result


def _funnel(frame: pd.DataFrame, target: dict[str, Counter]):
    keys = ["user_id","item_id"]
    anchors = frame.loc[frame.behavior_type.eq("pv")].groupby(keys).event_time_utc.min().rename("first")
    if anchors.empty:
        return
    anchors = anchors.reset_index()
    anchors["mature"] = anchors["first"] <= pd.Timestamp(END) - pd.Timedelta(days=1)
    anchors["cohort"] = anchors["first"].dt.tz_convert("Asia/Shanghai").dt.date.astype(str)
    merged = frame.loc[frame.behavior_type.ne("pv"), [*keys,"behavior_type","event_time_utc"]].merge(
        anchors.loc[anchors.mature, [*keys,"first"]], on=keys, how="inner", validate="many_to_one",
    )
    valid = merged.loc[
        merged.event_time_utc.gt(merged["first"])
        & merged.event_time_utc.lt(merged["first"] + pd.Timedelta(days=1))
    ]
    first_intent = valid.loc[valid.behavior_type.isin(["fav","cart"])].groupby(keys).event_time_utc.min()
    last_buy = valid.loc[valid.behavior_type.eq("buy")].groupby(keys).event_time_utc.max()
    anchors = anchors.join(first_intent.rename("first_intent"), on=keys).join(last_buy.rename("last_buy"), on=keys)
    for day, part in [("window",anchors), *anchors.groupby("cohort",sort=False)]:
        masks = {
            "anchors": pd.Series(True,index=part.index), "censored": ~part.mature, "entry": part.mature,
            "intent": part.first_intent.notna(), "direct": part.last_buy.notna(),
            "strict": part.last_buy.gt(part.first_intent),
        }
        for step, mask in masks.items():
            target[day][f"{step}_pairs"] += int(mask.sum())
            user_key = "users_with_censored_pairs" if step == "censored" else f"{step}_users"
            target[day][user_key] += int(part.loc[mask,"user_id"].nunique())


def reconcile():
    started = monotonic()
    traffic = defaultdict(Counter)
    times = defaultdict(Counter)
    days = defaultdict(Counter)
    conversion = Counter()
    funnel = defaultdict(Counter)
    repurchase = Counter()
    segments = Counter()
    segment_events = Counter()
    segment_bounds = {}
    category = Catalogue(["category_id"])
    item = Catalogue(["item_id"])
    pairs = Catalogue(["category_id","item_id"])
    ranked_items = _read("09_item")
    ranked_pairs = _read("10_category_items")

    with pq.ParquetFile(accepted_parquet(),page_checksum_verification=True) as parquet:
        assert parquet.num_row_groups == PARTITIONS
        item_keys, pair_keys = _pv_supported_groups(parquet)
        for bucket in range(parquet.num_row_groups):
            f = parquet.read_row_group(bucket).to_pandas()
            assert f.user_id.mod(PARTITIONS).eq(bucket).all(), "A user can span independent reductions"
            f["day"] = f.event_date_bj.astype(str)
            f = f.rename(columns={"event_hour_bj":"hour"})
            user_days = {}
            for key, part in [("window",f), *f.groupby("day",sort=False)]:
                active = set(part.user_id)
                browser = set(part.loc[part.behavior_type.eq("pv"),"user_id"])
                traffic[key].update({"events_total":len(part),"active_uv":len(active),"browser_uv":len(browser)})
                traffic[key].update(part.behavior_type.value_counts().to_dict())
                if key != "window":
                    user_days[key] = active
                else:
                    buyers = set(part.loc[part.behavior_type.eq("buy"),"user_id"])
                    intent = set(part.loc[part.behavior_type.isin(["fav","cart"]),"user_id"])
                    conversion.update({"buyer_uv":len(buyers),"browser_buyer_uv":len(browser & buyers),
                                       "browser_intent_uv":len(browser & intent)})
            for (day,hour,behavior), count in f.groupby(["day","hour","behavior_type"]).size().items():
                for key in (("day_hour",day,hour),("hour","",hour),("time_band","",hour//6*6)):
                    times[key][behavior] += int(count)
            for idx,day in enumerate(DAYS):
                active = user_days.get(day,set())
                days[day]["cohort_users"] += len(active)
                for lag in (1,3):
                    if idx+lag<len(DAYS):
                        days[day][f"d{lag}_users"] += len(active & user_days.get(DAYS[idx+lag],set()))
            _funnel(f,funnel)

            purchase = f.loc[f.behavior_type.eq("buy")].sort_values(["user_id","event_time_utc","item_id","category_id"])
            by_buyer = purchase.groupby("user_id",sort=False)
            per_user = by_buyer.agg(frequency=("user_id","size"),purchase_days=("day","nunique"),last=("day","max"))
            repeat = per_user.frequency.ge(2)
            repurchase.update({"buyer_uv":len(per_user),"purchase_events":len(purchase),
                               "repeated_event_users":int(repeat.sum()),"repeat_day_users":int(per_user.purchase_days.ge(2).sum())})
            gap = by_buyer.event_time_utc.diff().dt.total_seconds()
            previous_day = by_buyer.day.shift()
            cross = previous_day.notna() & previous_day.fillna("").lt(purchase.day)
            repurchase.update({"interval_count":int(gap.notna().sum()),"same_second_intervals":int(gap.eq(0).sum()),
                               "interval_seconds_sum":int(gap.sum()),"cross_day_intervals":int(cross.sum()),
                               "cross_day_seconds_sum":int(gap[cross].sum())})
            for row in per_user.itertuples():
                recency = (END.date() - date.fromisoformat(row.last)).days
                frequency = int(row.frequency)
                segment = ("recent" if recency <= 3 else "earlier") + (
                    "_repeat" if frequency >= 2 else "_single"
                )
                segments[segment] += 1
                segment_events[segment] += frequency
                r_min, r_max, f_min, f_max = segment_bounds.get(segment, (recency, recency, frequency, frequency))
                segment_bounds[segment] = (
                    min(r_min, recency), max(r_max, recency), min(f_min, frequency), max(f_max, frequency),
                )
            category.add(f)
            item.add(f[f.item_id.isin(item_keys)])
            pairs.add(f.merge(pair_keys,on=["category_id","item_id"],how="inner",validate="many_to_one"))

    traffic_rows = _read("01_traffic")
    assert len(traffic_rows) == len(DAYS) + 1
    for row in traffic_rows:
        assert row["scope"] == SAMPLE_SCOPE
        t = traffic[row["day_bj"] or "window"]
        _check(row,{k:int(t[k]) for k in ("events_total","pv","fav","cart","buy","browser_uv","active_uv")})
        _check(row,{"dau":int(t["active_uv"]) if row["grain"]=="day" else None,
                    "pv_per_browser":t["pv"]/t["browser_uv"] if t["browser_uv"] else None,
                    "pv_per_active_user":t["pv"]/t["active_uv"] if t["active_uv"] else None})
    time_rows = _read("02_time_profile")
    assert len(time_rows) == len(DAYS) * 24 + 24 + 4
    for row in time_rows:
        key=(row["grain"],row["day_bj"],int(row["hour_bj"] or row["band_start_hour"]))
        _check(row,{**{b:int(times[key][b]) for b in BEHAVIORS},"events_total":int(times[key].total())})

    t = traffic["window"]
    c = _read("03_conversion")[0]
    _check(c,{"pv":t["pv"],"intent":t["fav"]+t["cart"],"buy":t["buy"],"browser_uv":t["browser_uv"],**conversion,
              "buy_event_ratio":t["buy"]/t["pv"],"intent_event_ratio":(t["fav"]+t["cart"])/t["pv"],
              "overlap_purchase_rate":conversion["browser_buyer_uv"]/t["browser_uv"],
              "overlap_intent_rate":conversion["browser_intent_uv"]/t["browser_uv"]})
    funnel_rows = _read("04_ordered_funnel")
    assert len(funnel_rows) == len(DAYS) + 1
    for row in funnel_rows:
        expected = funnel[row["cohort_day_bj"] or "window"]
        _check(row,{name:expected[name] for name in (
            "anchors_pairs","anchors_users","censored_pairs","users_with_censored_pairs",
            "entry_pairs","entry_users","intent_pairs","intent_users","direct_pairs","direct_users",
            "strict_pairs","strict_users",
        )})
        for unit in ("users","pairs"):
            entry,intent,direct,strict = (expected[f"{step}_{unit}"] for step in ("entry","intent","direct","strict"))
            assert strict <= intent <= entry and strict <= direct <= entry
            suffix = "user" if unit == "users" else "pair"
            rates = {f"{metric}_{suffix}_rate": (num/den if den else None)
                     for metric,num,den in (("intent",intent,entry),("intent_to_buy",strict,intent),
                                            ("direct",direct,entry),("direct_only",direct-strict,entry),("strict",strict,entry))}
            _check(row,{f"direct_only_{unit}":direct-strict,**rates})
    retention_rows = _read("05_retention")
    assert len(retention_rows) == len(DAYS)
    for row in retention_rows:
        day = row["cohort_day_bj"]
        base = days[day]["cohort_users"]
        _check(row,{"cohort_users":base})
        for lag in (1,3):
            observable = DAYS.index(day)+lag<len(DAYS)
            count = days[day][f"d{lag}_users"] if observable else None
            _check(row,{f"d{lag}_observable":int(observable),f"d{lag}_users":count,
                        f"d{lag}_rate":count/base if count is not None and base else None})
    _check(_read("06_repurchase")[0],{
        **repurchase,"repeated_event_rate":repurchase["repeated_event_users"]/repurchase["buyer_uv"],
        "repeat_day_rate":repurchase["repeat_day_users"]/repurchase["buyer_uv"],
        "mean_gap_seconds":repurchase["interval_seconds_sum"]/repurchase["interval_count"],
        "mean_cross_day_gap_seconds":repurchase["cross_day_seconds_sum"]/repurchase["cross_day_intervals"],
    })
    rf_rows = _read("07_rf")
    assert len(rf_rows) == 4
    for row in rf_rows:
        segment=row["segment"]
        bounds = dict(zip(("minimum_r","maximum_r","minimum_f","maximum_f"),
                          segment_bounds.get(segment,(None,None,None,None)), strict=True))
        _check(row,{"buyer_uv":segments[segment],"purchase_events":segment_events[segment],
                    "buyer_share":segments[segment]/repurchase["buyer_uv"],**bounds})

    full_cats = _read("08_category")
    assert len(full_cats)==len(category.active)
    ordered_cats = sorted(category.active,key=lambda k:(-category.events[(k,"pv")],k))
    for rank,(row,key) in enumerate(zip(full_cats,ordered_cats,strict=True),1):
        m=category.measures(key)
        supported=m["pv"]>=PARAMS["category_pv_min"] and m["active_uv"]>=PARAMS["category_uv_min"]
        _check(row,{"category_id":key,"pv_rank":rank,**m,"sufficient_support":int(supported),
                    "purchase_user_rate":m["buyer_uv"]/m["active_uv"] if supported else None})
    for rows, accumulator in ((ranked_items,item),(ranked_pairs,pairs)):
        expected = _ranking(accumulator)
        for row, (expected_key, rank) in zip(rows,expected,strict=True):
            group = int(row["category_id"]) if "category_id" in row else None
            item_id = int(row["item_id"])
            key = (group,item_id) if group is not None else item_id
            assert key == expected_key, (key, expected_key)
            m=accumulator.measures(key)
            assert m["pv"]>=PARAMS["item_pv_min"] and m["active_uv"]>=PARAMS["item_uv_min"]
            _check(row,{"pv_rank":rank,**m,"purchase_user_rate":m["buyer_uv"]/m["active_uv"]})

    pool = {}
    for key,count in category.active.items():
        m=category.measures(key)
        if m["pv"]>=PARAMS["anomaly_pv_min"] and count>=PARAMS["anomaly_uv_min"]:
            pool[key]=m["buyer_uv"]/count
    midpoint=median(pool.values())
    expected_anomalies={k for k,rate in pool.items() if midpoint>0 and rate<=midpoint*float(PARAMS["anomaly_fraction"])}
    anomalies = _read("11_anomaly")
    assert {int(row["category_id"]) for row in anomalies}==set(pool)
    assert {int(row["category_id"]) for row in anomalies if row["is_candidate"]=="1"}==expected_anomalies
    for row in anomalies:
        key=int(row["category_id"])
        _check(row,{"baseline_median":midpoint,"baseline_categories":len(pool),"purchase_user_rate":pool[key],
                    "cutoff_rate":midpoint*float(PARAMS["anomaly_fraction"]),
                    "pv_min":PARAMS["anomaly_pv_min"],"active_uv_min":PARAMS["anomaly_uv_min"]})

    full_traffic = _read("full_traffic")
    full_window = next(row for row in full_traffic if row["grain"] == "window")
    full_days = [row for row in full_traffic if row["grain"] == "day"]
    assert all(row["scope"] == "full_valid_window_deduplicated" for row in full_traffic)
    assert len(full_days) == len(DAYS)
    for field in ("events_total", *BEHAVIORS):
        assert sum(int(row[field]) for row in full_days) == int(full_window[field])
    coverage = json.loads((OUTPUT/"category_coverage.json").read_text(encoding="utf-8"))
    assert coverage["sample_categories"] == len(full_cats)
    assert coverage["full_categories"] == len(full_cats) + coverage["uncovered_categories"]
    evidence={
        "status":"passed","method":"streamed Parquet row groups; independent Pandas/sets and Python aggregates",
        "parquet_user_partitions":PARTITIONS,"events":int(t["events_total"]),"distinct_active_users":int(t["active_uv"]),
        "queries_reconciled":11,"hour_rows":len(_read("02_time_profile")),
        "retention_cohorts":len(DAYS),"categories_checked":len(full_cats),
        "published_item_rows_checked":len(ranked_items),"published_category_item_rows_checked":len(ranked_pairs),
        "item_pv_support_groups_checked":len(item_keys),"category_item_pv_support_groups_checked":len(pair_keys),
        "anomaly_pool_checked":len(pool),"anomaly_candidates_checked":len(expected_anomalies),
        "full_reference_days_reconciled":len(full_days),"full_reference_events":int(full_window["events_total"]),
        "elapsed_seconds":round(monotonic()-started,3),
    }
    save_json(OUTPUT/"parquet_reconciliation.json",evidence)
    print(json.dumps(evidence,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    reconcile()
