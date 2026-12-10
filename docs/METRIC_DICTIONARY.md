# 电商行为 2.0 · 指标字典

版本为 Phase 03 v1。样本口径使用 `taobao_behavior_v2` 的 `phase02-v1-ce56e7bccfe48f9c`。只接受 `snapshot_load.status='complete'` 且已提交行数等于预期的快照。事件在五字段全局去重后计数。共同观察窗为北京时间 `[2017-11-25 00:00, 2017-12-04 00:00)`，SQL 以已验收的 `event_date_bj` 作日期筛选，以无时区转换的 UTC `DATETIME` 比较顺序。

全量范围为 Phase 02 的 `full_valid_window_deduplicated` 汇总。样本范围为同一窗口的稳定 5% 用户快照。分子与分母取自同一范围和筛选上下文，默认行为均包含在窗口内。计数在完整可观测范围内无事件时为 0，比率分母为 0 时为 NULL。未达到观察条件的分子和比率依下列规则为空。跨日期和分组的去重人数必须在所选范围重算。

## 流量与时间

| 中文 / English | 含义与分子 ÷ 分母 | 粒度 / 范围 | 筛选、不可观测及限制 | SQL |
| --- | --- | --- | --- | --- |
| 浏览量 / Page Views (PV) | `pv` 事件数 / 无 | 北京日、整个窗口（全量与样本） | 商品浏览行为，重复浏览可多次计数 | [01_traffic.sql](../sql/phase03/01_traffic.sql) |
| 浏览 UV / Viewing Users | 至少一条 `pv` 的去重用户数 / 无 | 北京日、整个窗口（样本） | 全量 Phase 02 汇总未提供浏览 UV，输出 NULL | [01_traffic.sql](../sql/phase03/01_traffic.sql) |
| 活跃 UV、DAU / Active Users, Daily Active Users | 至少一条任意行为的去重用户数 / 无 | 活跃 UV 为日或窗口，DAU 仅日（全量与样本） | DAU 跨日相加只得到用户日。窗口级 DAU 为 NULL | [01_traffic.sql](../sql/phase03/01_traffic.sql) |
| 人均浏览量 / PV per Viewing User, PV per Active User | PV ÷ 浏览 UV，或 PV ÷ 活跃 UV | 北京日、整个窗口（样本和全量活跃用户版） | 分母分别展示。全量浏览用户版不可观测。跨日按目标范围重算 | [01_traffic.sql](../sql/phase03/01_traffic.sql) |
| 行为量、分时段购买 / Event Volume, Purchases by Hour and Time Band | 四类行为分别计数 / 无 | 北京日、日期×小时、全窗小时和 6 小时时段。日为全量及样本，小时/时段为样本 | 时段左闭右开 00–06、06–12、12–18、18–24。峰谷按同范围的事件量比较，并列小时全部保留 | [01_traffic.sql](../sql/phase03/01_traffic.sql) · [02_time_profile.sql](../sql/phase03/02_time_profile.sql) |

## 事件比率与用户转化

| 中文 / English | 含义与分子 ÷ 分母 | 粒度 / 范围 | 筛选、不可观测及限制 | SQL |
| --- | --- | --- | --- | --- |
| 购买事件比、收藏加购事件比 / Purchase-to-PV Event Ratio, Intent-to-PV Event Ratio | `buy` 或 `cart+fav` 事件数 ÷ PV | 完整窗口（全量与样本独立计算） | 无序汇总，非人群概率。无 PV 时为 NULL | [03_conversion.sql](../sql/phase03/03_conversion.sql) |
| 浏览购买用户交集转化 / Viewer-to-Buyer User Overlap | 同一窗口同时有浏览和购买的用户数 ÷ 浏览用户数 | 窗口去重用户（样本） | 不限同商品或先后关系。收藏/加购用户交集使用同一浏览者分母 | [03_conversion.sql](../sql/phase03/03_conversion.sql) |
| 浏览后购买 / Ordered View-to-Buy | 合格锚点中，有严格晚于浏览的购买的用户/用户商品对 ÷ 合格浏览用户/用户商品对 | 首次浏览北京日、整窗，分别按用户和用户商品对（样本） | 同用户、同商品。锚为窗内首个 PV，后续事件距锚点小于 24 小时。只让拥有完整 24 小时观察机会的锚点进入分母，单列右截尾数量 | [04_ordered_funnel.sql](../sql/phase03/04_ordered_funnel.sql) |
| 严格路径漏斗 / Ordered View–Intent–Buy Funnel | 步骤分别为合格浏览、有后续收藏或加购、其后购买。步骤率用前一步人数/对数作分母，端到端用第一步作分母 | 首次浏览北京日、整窗，分别按用户和用户商品对（样本） | 在同一用户商品对上满足 `PV < intent < buy < PV + 24h`，同秒不计为后续。用户级各步骤按合格对投影到用户去重。零分母为 NULL | [04_ordered_funnel.sql](../sql/phase03/04_ordered_funnel.sql) |
| 仅命中直接路径 / Direct Path Only | 命中有序浏览购买但从未命中严格路径的人数/对数 ÷ 对应合格分母 | 与有序漏斗同粒度（样本） | 直接路径总体可包含严格路径。仅命中直接路径按当前日期筛选范围作集合差，不作为真实用户动机 | [04_ordered_funnel.sql](../sql/phase03/04_ordered_funnel.sql) |

合格锚点满足 `first_view_utc + INTERVAL 24 HOUR <= observation_end_utc`。购买和意向同时发生时，如果存在更早的合格意向仍可满足严格顺序。锚点取第一次窗内浏览，未对随后浏览重新开窗。用户跨多个商品或日期时，不能将单日路径人数累加作为窗内去重结果。

## 留存、复购与 RF

| 中文 / English | 含义与分子 ÷ 分母 | 粒度 / 范围 | 筛选、不可观测及限制 | SQL |
| --- | --- | --- | --- | --- |
| D1、D3 日活跃留存 / D1, D3 Active-user Retention | `活跃用户集(d) ∩ 活跃用户集(d+N)` 的人数 ÷ `活跃用户集(d)` 人数 | 北京 cohort 日，每个间隔独立（样本） | 任意行为为活跃，按日不同 cohort 可重叠。目标日未覆盖时回访人数和比率均为 NULL。目标日在窗但无交集时人数为 0。无倍率 | [05_retention.sql](../sql/phase03/05_retention.sql) |
| 多次购买事件率 / Multiple Purchase Event Rate | 窗内有 ≥2 条购买事件的用户数 ÷ 买家数 | 整个窗口、用户（样本） | 购买事件不等于可独立确认的订单。零买家为 NULL | [06_repurchase.sql](../sql/phase03/06_repurchase.sql) |
| 跨购买日重复率 / Multi-day Purchase Rate | 有 ≥2 个不同北京购买日的用户数 ÷ 买家数 | 整个窗口、用户（样本） | 跨日仍非订单口径，只观察这 9 天 | [06_repurchase.sql](../sql/phase03/06_repurchase.sql) |
| 购买间隔 / Interpurchase Event Interval | 同用户相邻购买事件的 UTC 秒差总和 ÷ 间隔数。同时输出跨北京日子集均值和支持数 | 购买事件对、最终按窗口汇总（样本） | 以 UTC、商品、品类顺序稳定排序。同秒的不同事件可产生 0 秒，无相邻购买则为空 | [06_repurchase.sql](../sql/phase03/06_repurchase.sql) |
| RF 最近购买与频次 / Recency and Frequency Segments | R 为参考北京日期 2017-12-04 减最近购买北京时间日历日期的天数。F 为窗口内购买事件数。分层占比为该层买家数 ÷ 全部买家数 | 买家归层，发布窗口×分层汇总（样本） | R≤3 覆盖最后三个北京日，F≥2 为多次购买事件。阈值便于解释且固定，相同 R/F 使用同一边界规则，不拆并列。不含金额或利润 | [07_rf.sql](../sql/phase03/07_rf.sql) |

## 商品、品类与异常

| 中文 / English | 含义与分子 ÷ 分母 | 粒度 / 范围 | 筛选、不可观测及限制 | SQL |
| --- | --- | --- | --- | --- |
| 商品、品类行为量和购买用户比率 / Observed Events and Buyer Share by Item or Category | 行为量为各行为事件数。比率为该组去重购买用户 ÷ 该组有任意行为的去重用户 | 窗口×商品、品类或品类商品对（样本） | 无序比例。品类支持度 PV≥100 且活跃用户≥50。全部已覆盖品类保留原始计数，未达阈值的比率展示为 NULL | [08_category.sql](../sql/phase03/08_category.sql) · [09_item.sql](../sql/phase03/09_item.sql) · [10_category_items.sql](../sql/phase03/10_category_items.sql) |
| 热门商品与品类内名次 / Item PV Rank and Within-category Rank | 分别按组内 PV 降序，以商品 ID 升序断并列。品类按 PV 后以品类 ID 排序 | 窗口×商品或品类商品对（样本） | 商品或品类商品对支持度 PV≥20、活跃用户≥10。商品全局 Top 100，每品类 Top 3。品类计数和排序保留全部覆盖组 | [08_category.sql](../sql/phase03/08_category.sql) · [09_item.sql](../sql/phase03/09_item.sql) · [10_category_items.sql](../sql/phase03/10_category_items.sql) |
| 全量品类覆盖 / Population Category Coverage | 样本可见的品类数 ÷ Phase 02 全量可见品类数。另报未覆盖组的全量事件数 | 窗口汇总，覆盖比较明示两范围 | 全量覆盖以 Phase 02 逐品类汇总为准，未覆盖组的样本比率不可计算 | [对账与覆盖率](../ecommerce_behavior/analysis/reconcile.py) |
| 高曝光低购买用户比候选 / High-exposure Low-buyer-share Candidate | 品类购买用户比率 ÷ 同一窗口、同一范围合格高曝光品类比率的中位数 | 窗口×品类（样本） | 候选池 PV≥5,000、任意行为用户≥1,000。购买用户比率≤中位数的 50% 入选。中位数为偶数池中间两值平均。基线为空或 0 时不标异常。输出阈值、支持度和基线。候选筛选不是因果归因 | [11_anomaly.sql](../sql/phase03/11_anomaly.sql) |
