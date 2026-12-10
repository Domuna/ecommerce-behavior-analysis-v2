"""Native Power BI page and visual definitions for the three Phase 04 pages."""

from hashlib import sha1

ROOT_SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition"
NAVY = "#142B49"
TEXT = "#223B56"
SLATE = "#536982"
PAPER = "#F1F5F9"
WHITE = "#FFFFFF"
BLUE = "#276AC1"
TEAL = "#168876"
ORANGE = "#CB6D22"
LINE = "#DEEBF6"
FONT = "Segoe UI"
W, H = 1600, 1000


def literal(value):
    if isinstance(value,bool):
        raw = "true" if value else "false"
    elif isinstance(value,(int,float)):
        raw = f"{value}D"
    else:
        raw = "'" + value.replace("'","''") + "'"
    return {"expr":{"Literal":{"Value":raw}}}


def color(hex_value):
    return {"solid":{"color":literal(hex_value)}}


def properties(**kwargs):
    return [{"properties":{key:literal(value) for key,value in kwargs.items()}}]


def column(table, name, alias=None):
    return ("Column",table,name,alias or name)


def measure(name, alias=None):
    return ("Measure","指标",name,alias or name)


def field(ref):
    kind, table, name, _ = ref
    return {kind:{"Expression":{"SourceRef":{"Entity":table}},"Property":name}}


def binding(ref, active):
    _,table,name,alias = ref
    return {"field":field(ref),"queryRef":f"{table}.{name}","nativeQueryRef":name,
            **({"displayName":alias} if alias!=name else {}),
            **({"active":True} if active else {})}


class Page:
    def __init__(self,key,name,title,subtitle):
        self.key, self.name = key, name
        self.items = {}
        self.filter_targets = {}
        self.text("header",(0,0,W,104),[(title,28,WHITE),(subtitle,12,"#CEE0F5")],background=NAVY)

    def visual(self,key,kind,box,*,title="",background=WHITE,query=None,sort=(),objects=None,border=True):
        name = sha1(f"{self.key}/{key}".encode()).hexdigest()[:20]
        x,y,w,h=box
        index=len(self.items)
        header = properties(show=bool(title), text=title, fontSize=14, fontFamily=FONT)
        header[0]["properties"]["fontColor"]=color(TEXT)
        bg = properties(show=background is not None,transparency=0)
        if background:
            bg[0]["properties"]["color"]=color(background)
        outline=properties(show=border,radius=8)
        outline[0]["properties"]["color"]=color(LINE)
        body = {"visualType":kind,"drillFilterOtherVisuals":False,
                "visualContainerObjects":{"title":header,"background":bg,"border":outline}}
        if query:
            body["query"]={"queryState":{
                role:{"projections":[binding(ref,role in ("Category","Series") or kind=="slicer") for ref in refs]}
                for role,refs in query.items()
            }}
            if sort:
                body["query"]["sortDefinition"]={"sort":[
                    {"field":field(ref),"direction":direction} for ref,direction in sort
                ]}
        if objects:
            body["objects"]=objects
        self.items[key]={
            "$schema":f"{ROOT_SCHEMA}/visualContainer/2.7.0/schema.json","name":name,
            "position":{"x":x,"y":y,"z":index*10,"width":w,"height":h,"tabOrder":index*10},
            "visual":body,
        }

    def text(self,key,box,lines,background=None):
        paragraphs=[{"textRuns":[{"value":message,"textStyle":{
            "fontFamily":FONT,"fontSize":f"{size}pt","color":hex_value,
            **({"fontWeight":"bold"} if size>=18 else {}),
        }}]} for message,size,hex_value in lines]
        self.visual(key,"textbox",box,background=background,border=False,
                    objects={"general":[{"properties":{"paragraphs":paragraphs}}]})

    def card(self,key,box,title,metric,background=WHITE,accent=NAVY,size=26):
        labels=properties(fontFamily=FONT,fontSize=size,labelDisplayUnits=1)
        labels[0]["properties"]["color"]=color(accent)
        self.visual(key,"card",box,title=title,background=background,
                    query={"Values":[measure(metric)]},
                    objects={"labels":labels,"categoryLabels":properties(show=False)})

    def chart(self,key,box,title,x,ys,*,kind="lineChart",palette=None,labels=False,sort_key=None):
        objects={
            "categoryAxis":properties(showAxisTitle=False,fontSize=10),
            "valueAxis":properties(showAxisTitle=False,fontSize=10),
            "legend":properties(show=len(ys)>1,position="Bottom",fontSize=10,titleText=""),
            "labels":properties(show=labels,labelDisplayUnits=1,fontSize=11),
        }
        if palette:
            objects["dataPoint"]=[
                {"properties":{"fill":color(hex_value)}, **(
                    {"selector":{"metadata":f"{ref[1]}.{ref[2]}"}} if len(ys)>1 else {})}
                for ref,hex_value in zip(ys,palette)
            ]
        self.visual(key,kind,box,title=title,query={"Category":[x],"Y":ys},
                    sort=[(sort_key or x,"Ascending")],objects=objects)

    def table(self,key,box,title,refs,sort=()):
        header=properties(fontSize=11,fontFamily=FONT)
        header[0]["properties"].update({"backColor":color("#E8F1FA"),"fontColor":color(TEXT)})
        self.visual(key,"tableEx",box,title=title,query={"Values":refs},sort=sort,
                    objects={"total":properties(totals=False),"columnHeaders":header,
                             "values":properties(fontSize=10,fontFamily=FONT),
                             "grid":properties(rowPadding=5)})

    def slicer(self,key,box,title,ref,targets):
        self.visual(key,"slicer",box,title=title,query={"Values":[ref]},
                    objects={"data":properties(mode="Dropdown"),"header":properties(show=False),
                             "selection":properties(singleSelect=False)})
        self.filter_targets[key]=set(targets)

    def definition(self):
        sources = [key for key, body in self.items.items() if body["visual"]["visualType"] not in ("textbox","card")]
        targets = [key for key, body in self.items.items() if body["visual"]["visualType"]!="textbox"]
        interactions = [{
            "source":self.items[source]["name"],"target":self.items[target]["name"],
            "type":"DataFilter" if target in self.filter_targets.get(source,()) else "NoFilter",
        } for source in sources for target in targets if source!=target]
        return {"$schema":f"{ROOT_SCHEMA}/page/2.0.0/schema.json","name":self.key,"displayName":self.name,
                "height":H,"width":W,"displayOption":"FitToPage",
                "objects":{"background":[{"properties":{"color":color(PAPER),"transparency":literal(0)}}]},
                "visualInteractions":interactions}


def traffic_page():
    p=Page("Traffic","流量大盘与转化","流量大盘与转化分析",
           "北京时间 2017.11.25–12.03  /  全量基础统计与 5% 用户样本")
    date=column("DimDate","日","北京时间")
    hour=column("DimHour","hour_bj","北京小时")
    p.slicer("date",(1100,15,472,74),"日期筛选 · 日趋势、小时分布、漏斗 cohort",date,
             {"pv","dau","actions","hours","hourbuy","cohort"})
    cards=[
        ("全量 PV · 整窗","全量整窗 PV"),
        ("全量活跃 UV · 整窗","全量整窗 活跃 UV"),
        ("样本 PV · 整窗","样本整窗 PV"),
        ("样本活跃 UV · 整窗","样本整窗 活跃 UV"),
        ("样本购买事件 / PV · 整窗","购买事件比"),
        ("样本浏览购买交集率 · 整窗","浏览购买交集率"),
    ]
    for index,(label,metric) in enumerate(cards):
        p.card(f"k{index}",(24+260*index,124,248,104),label,metric,accent=TEAL if index>=4 else NAVY)
    daily=(
        ("pv","每日 PV · 全量",[measure("全量每日 PV","PV")]),
        ("dau","每日活跃 UV · 5% 用户样本",[measure("样本 DAU","DAU")]),
        ("actions","每日意向与购买事件 · 5% 用户样本",
         [measure(f"样本日{kind}事件",kind) for kind in ("收藏","加购","购买")]),
    )
    for index,(key,title,values) in enumerate(daily):
        p.chart(key,(24+522*index,246,508,254),title,date,values,palette=[BLUE,TEAL,ORANGE])
    p.chart("hours",(24,518,374,244),"24 小时行为事件 · 样本",hour,[measure("样本时段事件","事件量")],
            palette=[BLUE])
    p.chart("hourbuy",(412,518,374,244),"24 小时购买事件 · 样本",hour,[measure("样本时段购买","购买事件")],
            kind="columnChart",palette=[TEAL])
    for key in ("hours","hourbuy"):
        p.items[key]["visual"]["objects"]["categoryAxis"][0]["properties"]["axisType"]=literal("Scalar")
    p.chart("funnel",(800,518,770,244),"严格 24 小时漏斗 · 整窗去重用户",column("FunnelStage","步骤"),
            [measure("严格漏斗人数","人数")],kind="barChart",palette=[BLUE],labels=True,
            sort_key=None)
    # Sort the monotone strict funnel by stage counts to retain the behavioral order.
    p.items["funnel"]["visual"]["query"]["sortDefinition"]={"sort":[
        {"field":field(measure("严格漏斗人数")),"direction":"Descending"}]}
    p.chart("cohort",(24,780,762,172),"首次浏览 cohort · 严格购买对 / 合格浏览对",date,
            [measure("Cohort 严格对转化","用户商品对")],palette=[TEAL])
    p.table("paths",(800,780,770,111),"整窗补充路径 · 同用户同商品",
            [measure("整窗有序购买用户","有序购买用户"),measure("用户有序购买比","有序用户率"),
             measure("用户严格漏斗率","严格用户率"),measure("整窗合格浏览用户商品对","合格对"),
             measure("整窗有序购买用户商品对","有序购买对"),measure("整窗严格购买用户商品对","严格购买对")])
    p.text("pathnote",(802,900,766,64),[("有序浏览后购买可跳过收藏或加购。严格路径需三步依序发生。",11,SLATE),
               ("仅纳入拥有完整 24 小时观察机会的首次浏览。整窗用户去重结果独立展示。",11,SLATE)])
    return p


def users_page():
    p=Page("Users","用户留存与分层","用户留存与购买行为分层",
           "5% 用户样本  /  北京时间 2017.11.25–12.03  /  RF 参考日 2017.12.04")
    date=column("DimDate","日","Cohort 北京日")
    p.slicer("date",(1100,15,472,74),"日期筛选 · 留存 cohort",date,{"retention","cohorts"})
    for index,(title,name) in enumerate([
        ("整窗买家","买家数"),("多次购买事件比例","多次购买事件比例"),("跨日购买比例","跨日购买比例"),
        ("相邻购买平均间隔","平均购买间隔"),("跨日购买平均间隔","平均跨日间隔"),
    ]):
        p.card(f"k{index}",(24+312*index,124,298,104),title,name,accent=TEAL if index in (1,2) else NAVY)
    p.chart("retention",(24,246,762,320),"D1 / D3 活跃留存 · 北京 cohort 日",date,
            [measure("D1 留存率","D1"),measure("D3 留存率","D3")],palette=[BLUE,TEAL])
    p.table("cohorts",(24,580,762,320),"回访对账 · 窗尾空白表示尚不可观测",
            [date, measure("留存 cohort 活跃人数","活跃"),measure("D1 回访人数","D1 人数"),
             measure("D1 留存率","D1"),measure("D3 回访人数","D3 人数"),measure("D3 留存率","D3")],
            sort=[(date,"Ascending")])
    p.text("rfheading",(800,245,770,91),[
        ("RF 购买行为四象限 · 整窗买家",20,NAVY),
        ("近期 R≤3 天  /  多次 F≥2 条购买事件  /  卡片为买家人数与占比",11,SLATE)])
    quadrants=(
        ("recentrepeat","近期多次","R≤3 · F≥2","观察品类偏好，测试相关商品提醒。","#E9F6F0",TEAL),
        ("recentsingle","近期单次","R≤3 · F=1","以使用指引和相关商品触达检验二次互动。","#EDF5FF",BLUE),
        ("earlierrepeat","较早多次","R≥4 · F≥2","选取历史偏好做回访，并设置对照组。","#EDF5FF",BLUE),
        ("earliersingle","较早单次","R≥4 · F=1","先测试轻量唤回，再依据响应决定触达频次。",WHITE,SLATE),
    )
    for idx,(key,metric,limits,action,bg,accent) in enumerate(quadrants):
        x=800+386*(idx%2); y=344+226*(idx//2)
        p.card(key,(x,y,374,135),f"{metric}  /  {limits}",metric,background=bg,accent=accent,size=22)
        p.text(key+"note",(x+3,y+141,370,61),[(action,12,SLATE)])
    p.table("gaps",(800,805,770,110),"相邻购买间隔 · 整窗事件计数",
            [measure("相邻购买间隔数","间隔总数"),measure("同秒间隔数","同秒间隔"),
             measure("跨日间隔数","跨日间隔"),measure("RF 买家合计","RF 合计")])
    p.text("footer",(28,916,1536,56),[
        ("留存使用任意行为活跃集合。日期筛选改变 cohort 起点。复购与 RF 使用固定窗口，购买事件无独立订单编号。",12,SLATE)])
    return p


def catalog_page():
    p=Page("Catalog","商品与品类运营","商品与品类运营分析",
           "5% 用户样本  /  北京时间 2017.11.25–12.03  /  排名、覆盖与候选均使用固定窗口")
    cards=(
        ("样本品类覆盖率","样本品类覆盖率"),
        ("全量品类数","全量覆盖品类"),
        ("样本未覆盖品类","样本未覆盖品类"),
        ("达到品类支持度","样本支持品类"),
        ("高曝光比较池","高曝光比较池"),
        ("规则候选","候选品类数"),
    )
    for index,(title,name) in enumerate(cards):
        p.card(f"k{index}",(24+260*index,124,248,100),title,name,
               background="#FFF3E7" if index==5 else WHITE,accent=ORANGE if index==5 else NAVY)
    category=column("CategoryWindow","category_label","品类")
    p.visual("scatter","scatterChart",(24,244,762,325),
             title="曝光与购买用户比率 · 样本支持组",
             query={"Category":[category],"X":[measure("散点 PV","PV")],"Y":[measure("品类购买用户比","购买用户比率")],
                    "Tooltips":[measure("品类买家数","分子 · 买家"),measure("品类活跃用户数","分母 · 活跃 UV")]},
             objects={"categoryAxis":properties(showAxisTitle=True,fontSize=10),"valueAxis":properties(showAxisTitle=True,fontSize=10),
                      "dataPoint":[{"properties":{"fill":color(TEAL)}}]})
    candidate="AnomalyCandidates"
    rate=measure("候选购买用户比","购买用户比")
    p.table("candidates",(800,244,770,325),"高曝光低购买用户比 · 规则候选",
            [column(candidate,"category_label","品类"),column(candidate,"pv","PV"),
             column(candidate,"buyer_uv","买家"),column(candidate,"active_uv","活跃 UV"),rate],
            sort=[(rate,"Ascending")])
    p.table("baseline",(800,582,770,104),"比较基线 · PV≥5,000 且活跃 UV≥1,000",
            [measure("基线中位数","同窗中位数"),measure("候选阈值","中位数的一半"),measure("高曝光比较池","基线品类数")])
    p.text("covernote",(28,587,748,73),[
        ("散点支持度为 PV≥100 且活跃 UV≥50。分子为买家，分母为品类活跃用户。",11,SLATE),
        ("样本未覆盖品类仅出现在全量汇总中。候选由规则筛选，仍需验证原因。",11,SLATE)])
    for key,table,title,dimensions,x,w in (
        ("topcat","CategoryTop","热门品类 · Top 12",[("category_label","品类")],24,492),
        ("topitem","ItemWindowTop","热门商品 · Top 100",[("item_label","商品")],530,478),
        ("within","CategoryItemWindowTop","品类内部商品 · 每类 Top 3",[("category_label","品类"),("item_label","商品")],1022,548),
    ):
        rank=column(table,"pv_rank","名次")
        label={"topcat":"热门品类","topitem":"商品","within":"品类商品"}[key]
        refs=[rank]+[column(table,*dimension) for dimension in dimensions]+[
            column(table,"pv","PV"),column(table,"active_uv","活跃 UV"),measure(label+"购买用户比","购买用户比")]
        order=[(rank,"Ascending")] if key!="within" else [(refs[1],"Ascending"),(rank,"Ascending")]
        p.table(key,(x,686,w,268),title,refs,sort=order)
    p.slicer("category",(1100,15,472,74),"品类筛选 · 仅用品类内部商品榜",column("DimCategory","品类"),{"within"})
    return p


def pages():
    return [traffic_page(),users_page(),catalog_page()]
