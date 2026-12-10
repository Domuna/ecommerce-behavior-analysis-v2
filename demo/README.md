# 人工合成数据演示

[Power BI 演示文件](ecommerce_behavior_demo.pbix) 含三页可交互报表，点击「刷新」会重新读取模型内部的人造聚合数据。[聚合输入](synthetic_aggregates.json) · [七项 DAX 校验](DEMO_CHECKS.dax)

| 页面 | 试用步骤 |
| --- | --- |
| [流量与转化](traffic.jpg) | 选择 04-04，日级 DAU 为 3,970。整窗样本 PV 仍为 359,000，严格漏斗仍为 6,210 → 2,190 → 535 |
| [留存与分层](users.jpg) | 选择 04-09，当日活跃基数可见，D1 与 D3 留存为空，固定窗 RF 合计为 1,720 |
| [商品与品类](catalog.jpg) | 选择合成品类 910000101，只收窄品类内商品榜至三行，比较池 14、候选 4 均保持 |

[无声 MP4，79 秒](demo.mp4) · [封面](cover.jpg) · [8 秒 GIF](preview.gif)

[离线 Mock 报告](ops_mock.md) · [结构化报告](ops_mock.json) · [模型输出 Schema](ops_output.schema.json)

运营报告和 Power BI 分别使用独立的合成聚合样例。见 [数据使用范围](../docs/DATA_POLICY.md) 与 [重建说明](../bi/README.md)。
