"""Build native DAX checks, taking the expected values from the accepted exports."""

import csv
from decimal import Decimal
import json
from pathlib import Path


def build_checks(export: Path):
    def read(name):
        with (export/f"{name}.csv").open(encoding="utf-8-sig") as file:
            return list(csv.DictReader(file))

    def window(name):
        return next(row for row in read(name) if row["grain"]=="window")

    tests = []

    def add(label, checks, display):
        tests.append(f'ROW("检查", "{label}", "状态", IF({" && ".join(checks)}, "PASS", "FAIL"), "实际值", {display})')

    def number(expression, value):
        return f"{expression} = {int(value)}"

    def ratio(expression,value):
        return f"ABS({expression} - {Decimal(value):f}) < 0.0000000005"

    def display(*fields):
        return ' & "  /  " & '.join(f'FORMAT({field}, "{fmt}")' for field,fmt in fields)

    integer="#,0"
    percent="0.00%"
    sample=window("01_traffic")
    full=window("full_traffic")
    add("01 流量范围",[
        number("[样本整窗 事件]",sample["events_total"]),number("[样本整窗 PV]",sample["pv"]),
        number("[样本整窗 活跃 UV]",sample["active_uv"]),number("[全量整窗 PV]",full["pv"]),
        number("[全量整窗 活跃 UV]",full["active_uv"]),
        'SELECTEDVALUE(DimSnapshot[status]) = "complete"',
    ],display(("[样本整窗 事件]",integer),("[样本整窗 活跃 UV]",integer),("[全量整窗 PV]",integer)))

    day='TREATAS({DATE(2017,12,2)}, DimDate[day_bj])'
    dynamic=lambda m: f"CALCULATE({m}, {day})"
    december=next(row for row in read("01_traffic") if row["day_bj"]=="2017-12-02")
    december_full=next(row for row in read("full_traffic") if row["day_bj"]=="2017-12-02")
    add("02 日期与小时",[
        number(dynamic("[样本 DAU]"),december["active_uv"]),
        number(dynamic("[全量每日 PV]"),december_full["pv"]),
        number(dynamic("[样本时段事件]"),december["events_total"]),
        number(dynamic("[样本时段购买]"),december["buy"]),
        "ISBLANK([样本 DAU])",
    ],display((dynamic("[样本 DAU]"),integer),(dynamic("[样本时段购买]"),integer)))

    conversion=read("03_conversion")[0]
    add("03 转化率口径",[
        ratio("[购买事件比]",conversion["buy_event_ratio"]),ratio("[浏览购买交集率]",conversion["overlap_purchase_rate"]),
    ],display(("[购买事件比]",percent),("[浏览购买交集率]",percent)))

    funnel=window("04_ordered_funnel")
    add("04 漏斗与固定窗口",[
        number("[整窗合格浏览用户]",funnel["entry_users"]),number("[整窗后续意向用户]",funnel["intent_users"]),
        number("[整窗有序购买用户]",funnel["direct_users"]),number("[整窗严格购买用户]",funnel["strict_users"]),
        number("[整窗严格购买用户商品对]",funnel["strict_pairs"]),
        number(dynamic("[整窗严格购买用户]"),funnel["strict_users"]),
        number(dynamic("[样本整窗 活跃 UV]"),sample["active_uv"]),
        ratio(dynamic("[浏览购买交集率]"),conversion["overlap_purchase_rate"]),
    ],display(("[整窗合格浏览用户]",integer),("[整窗后续意向用户]",integer),("[整窗严格购买用户]",integer)))

    cohort=next(row for row in read("04_ordered_funnel") if row["cohort_day_bj"]=="2017-12-02")
    add("05 日期作用于首次浏览",[
        number(dynamic("[Cohort 合格对]"),cohort["entry_pairs"]),
        number(dynamic("[Cohort 严格购买对]"),cohort["strict_pairs"]),
    ],display((dynamic("[Cohort 合格对]"),integer),(dynamic("[Cohort 严格购买对]"),integer)))

    first_day=lambda m: f"CALCULATE({m}, TREATAS({{DATE(2017,11,25)}},DimDate[day_bj]))"
    last_day=lambda m: f"CALCULATE({m}, TREATAS({{DATE(2017,12,3)}},DimDate[day_bj]))"
    retained=read("05_retention")[0]
    add("06 留存数值与不可观测",[
        ratio(first_day("[D1 留存率]"),retained["d1_rate"]),ratio(first_day("[D3 留存率]"),retained["d3_rate"]),
        f"ISBLANK({last_day('[D1 留存率]')})",f"ISBLANK({last_day('[D3 留存率]')})",
        f"ISBLANK({last_day('[D1 回访人数]')})",f"ISBLANK({last_day('[D3 回访人数]')})",
    ],display((first_day("[D1 留存率]"),percent),(first_day("[D3 留存率]"),percent))+' & "  /  窗尾 BLANK"')

    repurchase=read("06_repurchase")[0]
    add("07 复购与秒差",[
        number("[买家数]",repurchase["buyer_uv"]),number("[相邻购买间隔数]",repurchase["interval_count"]),
        number("[同秒间隔数]",repurchase["same_second_intervals"]),
        ratio("[多次购买事件比例]",repurchase["repeated_event_rate"]),
        ratio("[跨日购买比例]",repurchase["repeat_day_rate"]),
        ratio("[平均购买间隔]",Decimal(repurchase["mean_gap_seconds"])/3600),
        ratio("[平均跨日间隔]",Decimal(repurchase["mean_cross_day_gap_seconds"])/3600),
    ],display(("[买家数]",integer),("[多次购买事件比例]",percent),("[跨日购买比例]",percent)))

    rf=read("07_rf")
    rf_values=[f'CALCULATE([RF 分层买家], RFWindow[segment] = "{row["segment"]}")' for row in rf]
    add("08 RF 固定日期及四组",[
        *[number(value,row["buyer_uv"]) for value,row in zip(rf_values,rf)],
        number("[RF 买家合计]",repurchase["buyer_uv"]),
        number(dynamic("[RF 买家合计]"),repurchase["buyer_uv"]),
        'SELECTEDVALUE(RFWindow[reference_day_bj]) = DATE(2017,12,4)',
    ],display(*[(x,integer) for x in rf_values]))

    coverage=json.loads((export/"category_coverage.json").read_text(encoding="utf-8"))
    cat=read("08_category")
    add("09 品类覆盖和支持度",[
        number("[全量覆盖品类]",coverage["full_categories"]),number("[样本覆盖品类]",coverage["sample_categories"]),
        number("[样本未覆盖品类]",coverage["uncovered_categories"]),
        number("[样本支持品类]",sum(row["sufficient_support"]=="1" for row in cat)),
        "ISBLANK([品类购买用户比])",
    ],display(("[全量覆盖品类]",integer),("[样本覆盖品类]",integer),("[样本未覆盖品类]",integer)))

    items=read("09_item")
    pairs=read("10_category_items")
    check_category=pairs[0]["category_id"]
    category_filter=f"TREATAS({{{check_category}}}, DimCategory[category_id])"
    category_pair_count=sum(row["category_id"]==check_category for row in pairs)
    first_item_pv="CALCULATE(MAX(ItemWindowTop[pv]), ItemWindowTop[pv_rank] = 1)"
    add("10 榜单与品类筛选",[
        number("COUNTROWS(ItemWindowTop)",len(items)),number(first_item_pv,items[0]["pv"]),
        number("COUNTROWS(CategoryItemWindowTop)",len(pairs)),
        number(f"CALCULATE(COUNTROWS(CategoryItemWindowTop), {category_filter})",category_pair_count),
        number(f"CALCULATE(COUNTROWS(ItemWindowTop), {category_filter})",len(items)),
        number(dynamic("COUNTROWS(ItemWindowTop)"),len(items)),
    ],display(("COUNTROWS(ItemWindowTop)",integer),("COUNTROWS(CategoryItemWindowTop)",integer)))

    anomalies=read("11_anomaly")
    ids=[r["category_id"] for r in anomalies if r["is_candidate"]=="1"]
    expected="DATATABLE(\"category\", INTEGER, {" + ",".join(f"{{{value}}}" for value in ids) + "})"
    actual='SELECTCOLUMNS(AnomalyCandidates, "category", AnomalyCandidates[category_id])'
    add("11 异常候选与比较池",[
        number("[高曝光比较池]",len(anomalies)),number("[候选品类数]",len(ids)),
        ratio("[基线中位数]",anomalies[0]["baseline_median"]),ratio("[候选阈值]",anomalies[0]["cutoff_rate"]),
        f"ISEMPTY(EXCEPT({actual}, {expected}))",f"ISEMPTY(EXCEPT({expected}, {actual}))",
    ],display(("[高曝光比较池]",integer),("[候选品类数]",integer),("[候选阈值]",percent)))
    return "EVALUATE\nUNION(\n    " + ",\n    ".join(tests) + "\n)\nORDER BY [检查]\n"
