"""Build a portable Power BI demo using a wholly invented aggregate fixture."""

import argparse
import base64
import json
import zlib
from datetime import date, timedelta
from pathlib import Path
from statistics import median

from build_phase04 import ROOT, json_file, write_project
from phase04_model import model
from phase04_pages import pages

NAME = "ecommerce_behavior_demo"
SCOPE = "synthetic_phase06_demo"
FULL = "full_valid_window_deduplicated"
START = date(2025, 4, 1)
DATES = [(START + timedelta(days=i)).isoformat() for i in range(9)]
END = (START + timedelta(days=9)).isoformat()
BEHAVIORS = ("pv", "fav", "cart", "buy")
WEIGHTS = (14, 7, 4, 3, 2, 3, 5, 7, 10, 12, 14, 17, 16, 14, 14, 15, 17, 20, 22, 26, 30, 33, 29, 22)


def split_count(value):
    cumulative = 0
    previous = 0
    for weight in WEIGHTS:
        cumulative += weight
        next_total = (value*cumulative)//sum(WEIGHTS)
        yield next_total-previous
        previous = next_total


def catalog_rows():
    categories, items, pairs = [], [], []
    rates = (0.012, 0.025, 0.091, 0.072, 0.048, 0.022, 0.109, 0.068, 0.054,
             0.094, 0.081, 0.031, 0.062, 0.118, 0.047, 0.005, 0.042, 0.026)
    exposures = (19600,17650,15100,13300,12100,10800,9200,8400,7400,6800,6100,5550,5200,5010,2850,1490,750,70)
    for rank, (pv, rate) in enumerate(zip(exposures, rates, strict=True), 1):
        key = 910000100+rank
        active = max(17, pv//5)
        buyers = round(active*rate)
        buy = buyers + buyers//3
        fav, cart = pv//24, pv//12
        categories.append(dict(category_id=key,pv_rank=rank,pv=pv,buy=buy,active_uv=active,buyer_uv=buyers,
                               fav=fav,cart=cart,events_total=pv+buy+fav+cart,sufficient_support=int(pv>=100 and active>=50)))
        for position in range(1,4):
            product = 920001000+rank*10+position
            item_pv=round(pv/(position+9))
            if item_pv<20:
                continue
            item_uv=max(10,item_pv//3)
            item_buyers=round(item_uv*rate)
            item_fav,item_cart=item_pv//24,item_pv//12
            values=dict(item_id=product,pv=item_pv,buy=item_buyers,active_uv=item_uv,buyer_uv=item_buyers,
                        fav=item_fav,cart=item_cart,events_total=item_pv+item_buyers+item_fav+item_cart)
            pairs.append(dict(values,category_id=key,pv_rank=position))
            items.append(values)
    for rank, row in enumerate(sorted(items,key=lambda row:(-row["pv"],row["item_id"])),1):
        row["pv_rank"] = rank
    pool = [row for row in categories if row["pv"]>=5000 and row["active_uv"]>=1000]
    center = median(row["buyer_uv"]/row["active_uv"] for row in pool)
    comparison = [
        {**row, "purchase_user_rate":row["buyer_uv"]/row["active_uv"],"baseline_categories":len(pool),
         "baseline_median":center,"pv_min":5000,"active_uv_min":1000,"baseline_fraction":0.5,
         "cutoff_rate":center/2,"is_candidate":int(row["buyer_uv"]/row["active_uv"] <= center/2)}
        for row in pool
    ]
    return categories,items,pairs,comparison


def aggregate_fixture():
    pvs = (30200, 33100, 32900, 35900, 40200, 38800, 46700, 54100, 47100)
    active = (3380,3500,3810,3970,4110,4080,4520,5120,4710)
    buyers = 1720
    daily, hourly = [], []
    for i, day in enumerate(DATES):
        pv = pvs[i]
        counts = {"pv":pv,"fav":pv//37,"cart":pv//17,"buy":pv//83}
        daily.append(dict(day_bj=day,grain="day",**counts,events_total=sum(counts.values()),
                          active_uv=active[i],browser_uv=active[i]-102))
        hours = [list(split_count(counts[key])) for key in BEHAVIORS]
        for hour, quantities in enumerate(zip(*hours,strict=True)):
            hourly.append(dict(day_bj=day,hour_bj=hour,grain="day_hour",events_total=sum(quantities),
                               **dict(zip(BEHAVIORS,quantities,strict=True))))
    window = dict(day_bj="",grain="window",active_uv=6800,browser_uv=6460,
                  **{key:sum(row[key] for row in daily) for key in ("events_total",*BEHAVIORS)})
    full = [dict(row, **{key:row[key]*20+i*3 for key in (*BEHAVIORS,"active_uv")})
            for i,row in enumerate(daily)]
    for row in full:
        row["events_total"] = sum(row[k] for k in BEHAVIORS)
    window_full = dict(window,active_uv=136100,**{key:sum(row[key] for row in full) for key in ("events_total",*BEHAVIORS)})
    for row in [*full,window_full]:
        row["browser_uv"] = ""
    funnel = []
    for i, day in enumerate(DATES):
        entry = 4050+i*135 if i<8 else 0
        intent, direct, strict = entry//8, entry//11, entry//43
        funnel.append(dict(grain="cohort_day",cohort_day_bj=day,entry_pairs=entry,intent_pairs=intent,direct_pairs=direct,
                           strict_pairs=strict,direct_only_pairs=direct-strict,anchors_pairs=entry or 7100,censored_pairs=7100 if i==8 else 0,
                           entry_users=min(entry,active[i]),intent_users=intent*3//4,direct_users=direct*4//5,
                           strict_users=strict*4//5,direct_only_users=direct*4//5-strict*4//5))
    sum_keys = ("entry_pairs","intent_pairs","direct_pairs","strict_pairs","direct_only_pairs","anchors_pairs","censored_pairs")
    funnel_window = dict(grain="window",cohort_day_bj="",entry_users=6210,intent_users=2190,direct_users=1570,
                         strict_users=535,direct_only_users=1035,**{key:sum(row[key] for row in funnel) for key in sum_keys})
    retention = [
        dict(cohort_day_bj=day,cohort_users=active[i],d1_observable=int(i<8),d3_observable=int(i<6),
             d1_users=round(active[i]*0.71+i*12) if i<8 else "",d3_users=round(active[i]*0.59+i*17) if i<6 else "")
        for i,day in enumerate(DATES)
    ]
    groups=[("recent_repeat",740,4,1,3),("recent_single",330,1,1,3),
            ("earlier_repeat",420,2,4,9),("earlier_single",230,1,4,9)]
    cat,items,pairs,anomaly=catalog_rows()
    table_rows = {
        "01_traffic.csv":[*daily,window], "02_time_profile.csv":hourly, "03_conversion.csv":[
            {"pv":window["pv"],"buy":window["buy"],"intent":window["fav"]+window["cart"],
             "browser_uv":6460,"buyer_uv":buyers,"browser_buyer_uv":1650,"browser_intent_uv":3710}],
        "04_ordered_funnel.csv":[*funnel,funnel_window], "05_retention.csv":retention,
        "06_repurchase.csv":[dict(buyer_uv=buyers,purchase_events=window["buy"],repeated_event_users=1160,repeat_day_users=790,
                                  interval_count=window["buy"]-buyers,same_second_intervals=61,
                                  interval_seconds_sum=(window["buy"]-buyers)*102600,
                                  cross_day_intervals=945,cross_day_seconds_sum=945*180360)],
        "07_rf.csv":[dict(segment=label,reference_day_bj=END,buyer_uv=uv,purchase_events=uv*freq,minimum_f=min(2,freq),
                          maximum_f=freq+3 if freq>1 else 1,minimum_r=r0,maximum_r=r1)
                     for label,uv,freq,r0,r1 in groups],
        "08_category.csv":cat,"09_item.csv":items,"10_category_items.csv":pairs,"11_anomaly.csv":anomaly,
    }
    # Match the accepted export source shape. The records above are all literal or
    # deterministic synthetic aggregates and require no local source data.
    tables = {file:[dict(row,snapshot_id=NAME,scope=SCOPE) for row in rows] for file, rows in table_rows.items()}
    tables["full_traffic.csv"] = [dict(row,scope=FULL) for row in [*full,window_full]]
    return {"run_config":{"ledger":["complete",window["events_total"],window["events_total"]],
                          "sample_scope":SCOPE,"parameters":{"snapshot_id":NAME,"start_date":DATES[0],"end_date":END}},
            "category_coverage":{"full_categories":len(cat)+7,"sample_categories":len(cat),"uncovered_categories":7,
                                 "full_events_in_uncovered_categories":1440,"maximum_full_events_in_an_uncovered_category":331},
            "tables":tables}


def portable_model(fixture):
    database=model(Path("unused"))
    database["name"]=NAME
    metadata=database["model"]
    raw=json.dumps(fixture,ensure_ascii=False,separators=(",",":")).encode()
    payload=base64.b64encode(zlib.compress(raw,wbits=-15)).decode()
    metadata["expressions"]=[x for x in metadata["expressions"] if x["name"]!="BundlePath"]
    for expression in metadata["expressions"]:
        if expression["name"]=="SnapshotID":
            expression["expression"]=[f'"{NAME}"']
        if expression["name"]=="ExportBundle":
            expression["expression"]=[f'Json.Document(Binary.Decompress(Binary.FromText("{payload}",BinaryEncoding.Base64),Compression.Deflate))']
    dates=next(table for table in metadata["tables"] if table["name"]=="DimDate")
    script=dates["partitions"][0]["source"]["expression"]
    dates["partitions"][0]["source"]["expression"]=[
        line.replace("#date(2017,11,25)","#date(2025,4,1)").replace("#date(2017,12,4)","#date(2025,4,10)") for line in script]
    return database


def demo_pages():
    rules={"2017.11.25–12.03":"2025.04.01–04.09","2017.12.04":"2025.04.10","5% 用户样本":"合成样本",
           "23 个规则候选":"规则候选","1,957 个样本未覆盖品类":"示例未覆盖品类"}
    result=pages()
    for page in result:
        paragraphs=page.items["header"]["visual"]["objects"]["general"][0]["properties"]["paragraphs"]
        paragraphs[0]["textRuns"][0]["value"] += "  |  人工合成数据"
        for key, value in page.items.items():
            raw=json.dumps(value,ensure_ascii=False)
            for source,target in rules.items():
                raw=raw.replace(source,target)
            page.items[key]=json.loads(raw)
    return result


def dax_checks(fixture):
    tables=fixture["tables"]
    traffic=tables["01_traffic.csv"][-1]
    funnel=tables["04_ordered_funnel.csv"][-1]
    targets=tables["11_anomaly.csv"]
    day=tables["01_traffic.csv"][3]
    pair_key=tables["10_category_items.csv"][0]["category_id"]
    dates="TREATAS({DATE(2025,4,4)},DimDate[day_bj])"
    return f'''EVALUATE
ROW(
 "Sample PV", IF([样本整窗 PV]={traffic['pv']}, "PASS", "FAIL"),
 "Date slicer", IF(CALCULATE([样本 DAU],{dates})={day['active_uv']} && CALCULATE([样本整窗 PV],{dates})={traffic['pv']}, "PASS", "FAIL"),
 "Funnel", IF([整窗合格浏览用户]={funnel['entry_users']} && [整窗后续意向用户]={funnel['intent_users']} && [整窗严格购买用户]={funnel['strict_users']}, "PASS", "FAIL"),
 "Retention BLANK", IF(ISBLANK(CALCULATE([D1 留存率],TREATAS({{DATE(2025,4,9)}},DimDate[day_bj]))), "PASS", "FAIL"),
 "RF", IF([RF 买家合计]=1720, "PASS", "FAIL"),
 "Candidate", IF([高曝光比较池]={len(targets)} && [候选品类数]={sum(r['is_candidate'] for r in targets)}, "PASS", "FAIL"),
 "Category link", IF(CALCULATE(COUNTROWS(CategoryItemWindowTop),TREATAS({{{pair_key}}},DimCategory[category_id]))=3,"PASS","FAIL")
)\n'''


def build(output: Path):
    fixture=aggregate_fixture()
    output.mkdir(parents=True,exist_ok=True)
    write_project(output/"project",NAME,portable_model(fixture),demo_pages())
    json_file(output/"synthetic_aggregates.json",fixture)
    (output/"DEMO_CHECKS.dax").write_text(dax_checks(fixture),encoding="utf-8")
    print(output/"project"/f"{NAME}.pbip")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=ROOT/"data"/"v2"/"phase06"/"demo")
    build(parser.parse_args().out)
