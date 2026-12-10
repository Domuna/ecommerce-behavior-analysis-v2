"""Render operational evidence and unverified plans as a local report."""

from decimal import Decimal

METRIC_LABEL = {
    "pv": "浏览事件数（PV）", "buy": "购买事件数", "buyer_uv": "购买用户数（分子）",
    "active_uv": "任意行为活跃用户数（分母）", "purchase_user_rate": "品类购买用户比率",
    "baseline_median": "合格品类比率中位数", "cutoff_rate": "候选筛选阈值",
}


def percent(value):
    return f"{Decimal(value):.4%}" if value is not None else "不可用"


def markdown(report: dict) -> str:
    data = report["data"]
    baseline = data["comparison"]
    badge = "离线 Mock（固定规则演示）" if report["mode"] == "mock" else "DeepSeek（合成输入验收）"
    text = [
        "# Phase 05 · 运营分析", "",
        f"生成方式为 **{badge}**。运行状态为 `{report['status']}`。", "",
        f"- 快照 `{data['snapshot_id']}`，范围 `{data['scope']}`。",
        f"- 北京时间窗口为 [{data['start_date_bj']} 00:00, {data['end_date_bj_exclusive']} 00:00)。",
        "- 购买用户比率的分子为该品类有购买行为的去重用户，分母为该品类有任意行为的去重用户。",
        f"- 比较池 {baseline['baseline_categories']:,} 个品类，最低 PV {baseline['pv_min']:,}、最低活跃用户 {baseline['active_uv_min']:,}。"
        f" 品类等权中位数 {percent(baseline['baseline_median'])}，候选阈值 {percent(baseline['cutoff_rate'])}。",
        f"- 规则命中 {data['candidate_count']:,} 个，仅展示选中的 {len(report['results'])} 个。"
        " 该观察窗的聚合行为只能提供筛选依据。价格、库存、物流和商品质量需要额外证据。",
    ]
    if data["origin"] == "synthetic":
        text.extend(["", "本报告的计数、品类及时间窗均为人工合成，仅用于验证输出与处理流程。"])
    elif data["pool_availability"] == "summary_only":
        text.extend(["", "此输入仅提供候选和比较池元数据，未提供可独立复算中位数的品类明细。"])
    if not report["results"]:
        text.extend(["", "当前没有符合条件的候选，跳过模型分析。"])

    for row in report["results"]:
        text.extend(["", f"## {row['candidate_ref']} · 品类 {row['category_id']}", "",
                     f"输入选择依据为{row['selection_reason']}，运行状态为 `{row['status']}`。"])
        if row.get("analysis") is None:
            text.extend(["", "该次响应未通过验收，未生成诊断建议。"])
            continue
        analysis = row["analysis"]
        text.extend(["", "### 已验证的数据事实", "", "| 事实 | 值 | 证据字段 |", "| --- | ---: | --- |"])
        for fact in analysis["verified_facts"]:
            key, value = fact["metric"], fact["value"]
            shown = percent(value) if key in ("purchase_user_rate", "baseline_median", "cutoff_rate") else f"{int(value):,}"
            text.append(f"| {METRIC_LABEL[key]} | {shown} | `{fact['evidence_field']}` |")
        text.extend(["", "### 可能原因", ""])
        for item in analysis["possible_causes"]:
            fields = "、".join(METRIC_LABEL[key] for key in item["evidence"])
            text.append(f"- **{item['plan_id']}**。{item['cause']} 引用的指标为{fields}，用于排序验证优先级。")
        text.extend(["", "### 待验证假设", ""])
        for item in analysis["hypotheses_to_test"]:
            text.append(f"- **{item['plan_id']}**。需补充{item['data']} {item['method']}")
        text.extend(["", "### 建议行动及效果评估", ""])
        for item in analysis["actions"]:
            text.append(f"- **{item['plan_id']}**。{item['action']} {item['evaluation']}")
    return "\n".join(text) + "\n"
