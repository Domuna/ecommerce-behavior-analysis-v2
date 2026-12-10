"""Power Query inputs and explicit DAX for the local Phase 04 report."""

from dataclasses import dataclass, field
from pathlib import Path
import json

SNAPSHOT = "private-snapshot-required"
COUNT = "#,0"
PERCENT = "0.00%"
HOURS = '0.00" 小时"'
TYPE_M = {"int64": "Int64.Type", "double": "type number", "string": "type text", "dateTime": "type date"}


def mtext(value):
    return '"' + str(value).replace('"', '""') + '"'


@dataclass
class Table:
    name: str
    columns: dict
    query: str
    hidden_columns: set = field(default_factory=set)
    category: str | None = None
    keys: set = field(default_factory=set)

    def definition(self, measures=()):
        data = {
            "name": self.name,
            "columns": [
                {"name": col, "sourceColumn": col, "dataType": kind, "summarizeBy": "none",
                 **({"formatString": "MM-dd"} if kind == "dateTime" else {}),
                 **({"formatString": COUNT} if kind == "int64" else {}),
                 **({"isKey": True} if col in self.keys else {}),
                 **({"isHidden": True} if col in self.hidden_columns else {})}
                for col, kind in self.columns.items()
            ],
            "partitions": [{"name": self.name, "mode": "import",
                            "source": {"type": "m", "expression": self.query.splitlines()}}],
        }
        if self.category:
            data["dataCategory"] = self.category
        if measures:
            data["measures"] = list(measures)
        return data


def types(*, integer="", text="", date="", number=""):
    return {name: kind for names, kind in (
        (integer, "int64"), (text, "string"), (date, "dateTime"), (number, "double"),
    ) for name in names.split()}


def mtypes(columns):
    return "{" + ", ".join("{" + mtext(name) + ", " + TYPE_M[kind] + "}"
                           for name, kind in columns.items()) + "}"


def fact(name, filename, columns, *, grain=None, where=None, labels=(), sample=True):
    fields = ({"snapshot_id": "string"} if sample else {}) | columns
    rows = f'ReadAggregate({mtext(filename)}, {str(sample).lower()})'
    if grain:
        rows = f'Table.SelectRows({rows}, each [grain] = {mtext(grain)})'
    steps = [
        f"Raw = {rows}",
        f"Selected = Table.SelectColumns(Raw, {{{', '.join(map(mtext,fields))}}})",
        'Missing = Table.ReplaceValue(Selected, "", null, Replacer.ReplaceValue, Table.ColumnNames(Selected))',
        f'Typed = Table.TransformColumnTypes(Missing, {mtypes(fields)}, "en-US")',
    ]
    current = "Typed"
    if where:
        steps.append(f"Filtered = Table.SelectRows(Typed, each {where})")
        current = "Filtered"
    for index, key in enumerate(labels):
        target = f"Label{index}"
        new_column = key.replace("_id","_label")
        steps.append(f' {target} = Table.AddColumn({current}, "{new_column}", '
                     f'each Text.From([{key}], "en-US"), type text)')
        fields[new_column] = "string"
        current = target
    return Table(name, fields, "let\n    " + ",\n    ".join(steps) + "\nin " + current,
                 {"snapshot_id"} if sample else set())


def tables():
    traffic = types(integer="events_total pv fav cart buy active_uv", date="day_bj")
    sample_traffic = traffic | {"browser_uv": "int64"}
    funnel = types(integer="anchors_pairs censored_pairs entry_pairs intent_pairs direct_pairs strict_pairs "
                           "entry_users intent_users direct_users strict_users direct_only_pairs direct_only_users")
    catalog = types(integer="events_total pv fav cart buy active_uv buyer_uv pv_rank")
    anomaly = types(integer="category_id pv buy active_uv buyer_uv baseline_categories pv_min active_uv_min is_candidate",
                    number="baseline_median cutoff_rate baseline_fraction")
    return [
        Table("DimDate", {"day_bj": "dateTime", "日": "string"}, """let
    Start = #date(2017,11,25),
    End = #date(2017,12,4),
    Calendar = Table.FromList(List.Dates(Start, Duration.Days(End-Start), #duration(1,0,0,0)), Splitter.SplitByNothing(), {"day_bj"}),
    Dates = Table.TransformColumnTypes(Calendar, {{"day_bj",type date}}),
    Labels = Table.AddColumn(Dates,"日",each Date.ToText([day_bj], "MM-dd"),type text)
in Labels""", category="Time", keys={"day_bj"}),
        Table("DimHour", {"hour_bj":"int64","小时":"string","时段":"string"}, """let
    Hours = Table.FromList({0..23},Splitter.SplitByNothing(),{"hour_bj"}),
    Typed = Table.TransformColumnTypes(Hours,{{"hour_bj",Int64.Type}}),
    Labels = Table.AddColumn(Typed,"小时",each Text.PadStart(Text.From([hour_bj]),2,"0") & "时",type text),
    Bands = Table.AddColumn(Labels,"时段",each {"00–06","06–12","12–18","18–24"}{Number.IntegerDivide([hour_bj],6)},type text)
in Bands""", keys={"hour_bj"}),
        Table("DimSnapshot", types(text="snapshot_id status scope", integer="expected_rows", date="start_date end_date"),
              """#table(type table [snapshot_id=text,status=text,scope=text,expected_rows=Int64.Type,start_date=date,end_date=date],
    {{SnapshotID, RunConfig[ledger]{0}, RunConfig[sample_scope], RunConfig[ledger]{1},
      Date.FromText(RunConfig[parameters][start_date]), Date.FromText(RunConfig[parameters][end_date])}})""",
              keys={"snapshot_id"}),
        Table("DimCategory", types(integer="category_id",text="品类"), """let
    Raw = ReadAggregate("08_category.csv",true),
    Keys = Table.Distinct(Table.SelectColumns(Raw,{"category_id"})),
    Typed = Table.TransformColumnTypes(Keys,{{"category_id",Int64.Type}},"en-US"),
    Labels = Table.AddColumn(Typed,"品类",each Text.From([category_id],"en-US"),type text)
in Labels""", keys={"category_id"}),
        Table("FunnelStage", types(integer="stage",text="步骤"), '''#table(type table [stage=Int64.Type, 步骤=text],
    {{1,"浏览"},{2,"收藏或加购"},{3,"购买"}})''', keys={"stage"}),
        fact("TrafficDailySample", "01_traffic.csv", sample_traffic, grain="day"),
        fact("TrafficWindowSample", "01_traffic.csv", sample_traffic, grain="window"),
        fact("TrafficDailyFull", "full_traffic.csv", traffic, grain="day", sample=False),
        fact("TrafficWindowFull", "full_traffic.csv", traffic, grain="window", sample=False),
        fact("TimeByDayHour", "02_time_profile.csv",
             types(integer="hour_bj events_total pv fav cart buy", date="day_bj"), grain="day_hour"),
        fact("ConversionWindow", "03_conversion.csv",
             types(integer="pv intent buy browser_uv buyer_uv browser_buyer_uv browser_intent_uv")),
        fact("OrderedFunnelCohort", "04_ordered_funnel.csv", funnel | {"cohort_day_bj":"dateTime"}, grain="cohort_day"),
        fact("OrderedFunnelWindow", "04_ordered_funnel.csv", funnel, grain="window"),
        fact("RetentionCohort","05_retention.csv",
             types(integer="cohort_users d1_observable d3_observable d1_users d3_users", date="cohort_day_bj")),
        fact("RepurchaseWindow","06_repurchase.csv",
             types(integer="buyer_uv purchase_events repeated_event_users repeat_day_users interval_count "
                           "same_second_intervals interval_seconds_sum cross_day_intervals cross_day_seconds_sum")),
        fact("RFWindow","07_rf.csv",
             types(integer="buyer_uv purchase_events minimum_r maximum_r minimum_f maximum_f",
                   text="segment", date="reference_day_bj")),
        fact("CategoryWindow","08_category.csv",catalog | types(integer="category_id sufficient_support"),labels=("category_id",)),
        fact("CategoryTop","08_category.csv",catalog | types(integer="category_id sufficient_support"),
             where="[pv_rank] <= 12", labels=("category_id",)),
        fact("ItemWindowTop","09_item.csv",catalog | {"item_id":"int64"}, labels=("item_id",)),
        fact("CategoryItemWindowTop","10_category_items.csv",catalog | types(integer="category_id item_id"),
             labels=("category_id","item_id")),
        fact("CategoryAnomalyWindow","11_anomaly.csv",anomaly,labels=("category_id",)),
        fact("AnomalyCandidates","11_anomaly.csv",anomaly,where="[is_candidate] = 1", labels=("category_id",)),
        Table("CategoryCoverage", types(integer="full_categories sample_categories uncovered_categories "
                                             "full_events_in_uncovered_categories maximum_full_events_in_an_uncovered_category"),
              '''let
    Reference = ExportBundle[category_coverage],
    Fields = {"full_categories","sample_categories","uncovered_categories","full_events_in_uncovered_categories",
              "maximum_full_events_in_an_uncovered_category"},
    Row = Table.SelectColumns(Table.FromRecords({Reference}),Fields),
    Typed = Table.TransformColumnTypes(Row,List.Transform(Fields,each {_,Int64.Type}),"en-US")
in Typed'''),
        Table("指标", {"Anchor":"int64"}, "#table(type table [Anchor=Int64.Type], {{0}})", {"Anchor"}),
    ]


def measures():
    result = []

    def define(name, expression, fmt=COUNT, folder="流量"):
        result.append({"name":name, "expression":expression, "formatString":fmt, "displayFolder":folder})

    def total(name, table, col, folder="流量"):
        define(name, f"SUM('{table}'[{col}])", folder=folder)

    for scope, label in (("Sample","样本"),("Full","全量")):
        for metric, col in (("PV","pv"),("事件","events_total"),("活跃 UV","active_uv")):
            total(f"{label}整窗 {metric}",f"TrafficWindow{scope}",col)
        total(f"{label}每日 PV",f"TrafficDaily{scope}","pv")
        define(f"{label} DAU",f"IF(HASONEVALUE(DimDate[day_bj]), MAX(TrafficDaily{scope}[active_uv]))")
    total("样本整窗浏览 UV","TrafficWindowSample","browser_uv")
    for name, column in (("浏览","pv"),("收藏","fav"),("加购","cart"),("购买","buy")):
        total(f"样本日{name}事件","TrafficDailySample",column)
    total("样本时段事件","TimeByDayHour","events_total")
    total("样本时段购买","TimeByDayHour","buy")
    define("购买事件比","DIVIDE(SUM(ConversionWindow[buy]), SUM(ConversionWindow[pv]))",PERCENT,"转化")
    define("浏览购买交集率","DIVIDE(SUM(ConversionWindow[browser_buyer_uv]), SUM(ConversionWindow[browser_uv]))",PERCENT,"转化")
    for unit, col_suffix in (("用户","users"),("用户商品对","pairs")):
        for stage, col in (("合格浏览","entry"),("后续意向","intent"),("有序购买","direct"),("严格购买","strict"),("仅直接路径","direct_only")):
            total(f"整窗{stage}{unit}","OrderedFunnelWindow",f"{col}_{col_suffix}","转化")
        for name,col in (("有序购买比","有序购买"),("严格漏斗率","严格购买")):
            define(f"{unit}{name}",f"DIVIDE([整窗{col}{unit}], [整窗合格浏览{unit}])",PERCENT,"转化")
    define("严格漏斗人数","SWITCH(SELECTEDVALUE(FunnelStage[stage]), 1, [整窗合格浏览用户], 2, [整窗后续意向用户], 3, [整窗严格购买用户])",folder="转化")
    for name,col in (("合格对","entry_pairs"),("严格购买对","strict_pairs")):
        total(f"Cohort {name}","OrderedFunnelCohort",col,"转化")
    define("Cohort 严格对转化","DIVIDE([Cohort 严格购买对], [Cohort 合格对])",PERCENT,"转化")

    total("留存 cohort 活跃人数","RetentionCohort","cohort_users","留存")
    for lag in (1,3):
        define(f"D{lag} 回访人数",f"SUM(RetentionCohort[d{lag}_users])",folder="留存")
        define(f"D{lag} 可观测基数",f"CALCULATE([留存 cohort 活跃人数], RetentionCohort[d{lag}_observable] = 1)",folder="留存")
        define(f"D{lag} 留存率",f"DIVIDE([D{lag} 回访人数], [D{lag} 可观测基数])",PERCENT,"留存")
    total("买家数","RepurchaseWindow","buyer_uv","购买")
    for name,col in (("多次购买事件人数","repeated_event_users"),("跨购买日人数","repeat_day_users"),
                     ("相邻购买间隔数","interval_count"),("同秒间隔数","same_second_intervals"),
                     ("跨日间隔数","cross_day_intervals")):
        total(name,"RepurchaseWindow",col,"购买")
    define("多次购买事件比例","DIVIDE([多次购买事件人数], [买家数])",PERCENT,"购买")
    define("跨日购买比例","DIVIDE([跨购买日人数], [买家数])",PERCENT,"购买")
    define("平均购买间隔","DIVIDE(SUM(RepurchaseWindow[interval_seconds_sum]), [相邻购买间隔数] * 3600)",HOURS,"购买")
    define("平均跨日间隔","DIVIDE(SUM(RepurchaseWindow[cross_day_seconds_sum]), [跨日间隔数] * 3600)",HOURS,"购买")
    total("RF 分层买家","RFWindow","buyer_uv","RF")
    define("RF 买家合计","CALCULATE([RF 分层买家], REMOVEFILTERS(RFWindow[segment]))",folder="RF")
    define("RF 分层占比","DIVIDE([RF 分层买家], [RF 买家合计])",PERCENT,"RF")
    for name, key in (("近期多次","recent_repeat"),("近期单次","recent_single"),
                      ("较早多次","earlier_repeat"),("较早单次","earlier_single")):
        define(name,
               f'VAR People = CALCULATE([RF 分层买家], RFWindow[segment] = "{key}")\n'
               'RETURN FORMAT(People, "#,0") & "  ·  " & FORMAT(DIVIDE(People, [RF 买家合计]), "0.00%")',
               "", "RF")

    for name,col in (("全量覆盖品类","full_categories"),("样本覆盖品类","sample_categories"),("样本未覆盖品类","uncovered_categories"),
                     ("未覆盖品类全量事件","full_events_in_uncovered_categories")):
        total(name,"CategoryCoverage",col,"品类")
    define("样本品类覆盖率","DIVIDE([样本覆盖品类], [全量覆盖品类])",PERCENT,"品类")
    define("样本支持品类","CALCULATE(COUNTROWS(CategoryWindow), CategoryWindow[sufficient_support] = 1)",folder="品类")
    define("散点 PV","IF(SELECTEDVALUE(CategoryWindow[sufficient_support]) = 1, SUM(CategoryWindow[pv]))",folder="品类")
    define("品类买家数","IF(HASONEVALUE(CategoryWindow[category_id]), SUM(CategoryWindow[buyer_uv]))",folder="品类")
    define("品类活跃用户数","IF(HASONEVALUE(CategoryWindow[category_id]), SUM(CategoryWindow[active_uv]))",folder="品类")
    for table, name, key in (
        ("CategoryWindow","品类","category_id"),("CategoryTop","热门品类","category_id"),
        ("ItemWindowTop","商品","item_id"),("CategoryItemWindowTop","品类商品","item_id"),
        ("AnomalyCandidates","候选","category_id"),
    ):
        one_group = f"HASONEVALUE({table}[{key}])"
        if table=="CategoryItemWindowTop":
            one_group += " && HASONEVALUE(CategoryItemWindowTop[category_id])"
        if table in ("CategoryWindow","CategoryTop"):
            one_group += f" && SELECTEDVALUE({table}[sufficient_support]) = 1"
        define(f"{name}购买用户比",f"IF({one_group}, DIVIDE(SUM({table}[buyer_uv]), SUM({table}[active_uv])))",PERCENT,"品类")
    define("候选品类数","CALCULATE(COUNTROWS(AnomalyCandidates), REMOVEFILTERS(DimCategory))",folder="异常")
    define("高曝光比较池","MAX(CategoryAnomalyWindow[baseline_categories])",folder="异常")
    define("基线中位数","MAX(CategoryAnomalyWindow[baseline_median])",PERCENT,"异常")
    define("候选阈值","MAX(CategoryAnomalyWindow[cutoff_rate])",PERCENT,"异常")
    return result


def model(bundle: Path):
    table_defs = tables()
    table_measures = measures()
    source = """(fileName as text, isSample as logical) as table =>
let
    Checked = if RunConfig[ledger]{0} <> "complete" or RunConfig[ledger]{1} <> RunConfig[ledger]{2}
                 or RunConfig[parameters][snapshot_id] <> SnapshotID
              then error "The Phase 03 export requires the accepted complete snapshot." else ExportBundle[tables],
    Headers = Table.FromRecords(Record.Field(Checked,fileName)),
    Selected = if isSample
        then Table.SelectRows(Headers, each [snapshot_id] = SnapshotID and [scope] = RunConfig[sample_scope])
        else Table.SelectRows(Headers, each [scope] = "full_valid_window_deduplicated")
in Selected"""
    expressions = [
        ("BundlePath",mtext(bundle) + ' meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]'),
        ("SnapshotID",mtext(SNAPSHOT)),
        ("ExportBundle","Json.Document(File.Contents(BundlePath))"),
        ("RunConfig","ExportBundle[run_config]"),
        ("ReadAggregate",source),
    ]
    joined = [
        ("TrafficDailySample","day_bj","DimDate","day_bj"), ("TrafficDailyFull","day_bj","DimDate","day_bj"),
        ("TimeByDayHour","day_bj","DimDate","day_bj"), ("TimeByDayHour","hour_bj","DimHour","hour_bj"),
        ("OrderedFunnelCohort","cohort_day_bj","DimDate","day_bj"),
        ("RetentionCohort","cohort_day_bj","DimDate","day_bj"),
        ("CategoryItemWindowTop","category_id","DimCategory","category_id"),
    ] + [(t.name,"snapshot_id","DimSnapshot","snapshot_id") for t in table_defs
         if t.name!="DimSnapshot" and "snapshot_id" in t.columns]
    return {
        "name": "ecommerce_behavior_v2", "compatibilityLevel": 1600,
        "model": {
            "culture": "zh-CN", "sourceQueryCulture": "en-US", "defaultPowerBIDataSourceVersion":"powerBI_V3",
            "tables": [t.definition(table_measures if t.name=="指标" else ()) for t in table_defs],
            "expressions": [{"name":name,"kind":"m","expression":body.splitlines()} for name,body in expressions],
            "relationships": [
                {"name":f"{src}_{col}_{dim}", "fromTable":src,"fromColumn":col,
                 "toTable":dim,"toColumn":key,"fromCardinality":"many","toCardinality":"one",
                 "crossFilteringBehavior":"oneDirection"}
                for src,col,dim,key in joined
            ],
            "annotations": [{"name":"PBI_QueryOrder","value":json.dumps([t.name for t in table_defs],ensure_ascii=False)}],
        },
    }


def model_diagram():
    def diagram(ordinal, name, positions, zoom):
        return {"ordinal":ordinal,"name":name,"zoomValue":zoom,"scrollPosition":{"x":0,"y":0},
                "pinKeyFieldsToTop":True,"showExtraHeaderInfo":False,"hideKeyFieldsWhenCollapsed":False,
                "tablesLocked":False,"nodes":[
                    {"nodeIndex":table,"location":{"x":x,"y":y},"size":{"width":228,"height":h},"zIndex":0}
                    for table,x,y,h in positions
                ]}

    overview = [(name,25+(i%5)*275,25+(i//5)*205,154) for i,name in enumerate(t.name for t in tables())]
    date = [
        ("DimHour",30,35,118),("DimDate",377,35,118),("DimSnapshot",724,35,152),
        ("TimeByDayHour",30,258,177),("RetentionCohort",287,258,177),
        ("OrderedFunnelCohort",544,258,177),("TrafficDailySample",801,258,159),
        ("TrafficDailyFull",378,506,132),("TrafficWindowSample",801,482,157),
    ]
    catalog = [
        ("DimCategory",36,30,116),("DimSnapshot",370,30,145),("CategoryCoverage",713,30,160),
        ("CategoryItemWindowTop",36,275,181),("CategoryWindow",288,275,181),
        ("ItemWindowTop",540,275,181),("AnomalyCandidates",792,275,181),
    ]
    return {"version":"1.1.0","defaultDiagram":"所有表","selectedDiagram":"日期、小时与快照",
            "diagrams":[diagram(0,"所有表",overview,63),diagram(1,"日期、小时与快照",date,88),
                        diagram(2,"品类与快照",catalog,90)]}
