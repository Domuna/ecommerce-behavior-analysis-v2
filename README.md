# 电商用户行为分析 2.0

基于历史行为日志分析流量、转化、留存、复购、RF 和品类表现。项目用 Python 流式处理亿级日志，全量统计用于回答规模和覆盖类问题，稳定抽取 5% 的用户用于需要完整行为序列的分析。MySQL 查询复用统一指标口径，Power BI 用三页交互报表展示结果，AI 辅助模块将品类筛选证据整理为可核查的运营建议。

## 公开演示

**本页所有看板、样例数字和 AI 输出均使用人工合成数据。**

[![Power BI 人工合成看板交互预览](demo/preview.gif)](demo/demo.mp4)

[v2.0.0 发布及下载](https://github.com/Domuna/ecommerce-behavior-analysis-v2/releases/tag/v2.0.0)

[下载 79 秒完整视频](https://github.com/Domuna/ecommerce-behavior-analysis-v2/releases/download/v2.0.0/demo.mp4) · [下载合成 PBIX](https://github.com/Domuna/ecommerce-behavior-analysis-v2/releases/download/v2.0.0/ecommerce_behavior_demo.pbix) · [下载 SHA-256 清单](https://github.com/Domuna/ecommerce-behavior-analysis-v2/releases/download/v2.0.0/SHA256SUMS.txt)

| 流量大盘与转化 | 留存、复购与 RF | 商品与品类运营 |
| --- | --- | --- |
| [![流量大盘与转化，人工合成数据](demo/traffic.jpg)](demo/traffic.jpg) | [![留存、复购与 RF，人工合成数据](demo/users.jpg)](demo/users.jpg) | [![商品与品类运营，人工合成数据](demo/catalog.jpg)](demo/catalog.jpg) |

## 技术实现

- Python、NumPy 和 PyArrow 分块读取 ZIP，用磁盘分区进行五字段全局去重，使用 SHA-256 按用户稳定抽样并写入版本化 Parquet。
- MySQL 在事务内提交事件批次和进度，使用唯一约束及内容校验支持续载和幂等加载。业务查询按同一快照、北京时间和范围计算。
- Power BI 导入聚合结果。共享日期、小时和快照维度连接适当粒度的结果表。显式 DAX 区分按日响应和固定整窗指标。
- AI 辅助运营分析支持本地 SQL 结果和离线 Mock，校验输出契约及事实引用。模型接口支持超时、有限重试、调用预算和缓存，联网入口只接受内置人工合成输入。

[项目架构](docs/ARCHITECTURE.md) · [指标字典](docs/METRIC_DICTIONARY.md) · [数据来源及使用范围](docs/DATA_POLICY.md) · [版本更新](docs/CHANGELOG.md)

## Windows 快速开始

需要 Windows x64 和 Python 3.13。本项目以 CPython 3.13.5 实测。若命令行的 Python 指向 Windows 应用别名，请把首条命令中的 `py -3.13` 换成已经安装的解释器绝对路径。

```powershell
git clone https://github.com/Domuna/ecommerce-behavior-analysis-v2.git
cd ecommerce-behavior-analysis-v2
py -3.13 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
& $python -m ecommerce_behavior doctor
& $python -m unittest discover -s tests -v
& $python -m ecommerce_behavior.ops_analysis --source synthetic --mode mock --limit 2 --max-calls 0
```

三条离线验证命令均可在没有数据集、数据库和 API Key 的环境运行。Mock 在 `data/v2/phase05/` 生成 JSON 和 Markdown。也可直接查看 [合成报告](demo/ops_mock.md) 和 [输出 Schema](demo/ops_output.schema.json)。

用 Power BI Desktop 打开 [合成 PBIX](demo/ecommerce_behavior_demo.pbix)，点击主页的「刷新」。数据随模型内置，日期和品类切片器可直接试用。若需要从代码重建 PBIP，参阅 [BI 构建说明](bi/README.md)。

## 数据范围与限制

历史数据来源为 [阿里云天池 User Behavior Data from Taobao for Recommendation](https://tianchi.aliyun.com/dataset/649)。历史分析使用 2017 年 11 月 25 日至 12 月 3 日的北京时间窗口。公开候选仅包含程序、方法文档与人工合成素材。持有来源数据及适用授权时可本地复现历史分析，具体运行需提供对应的快照校验信息。

历史日志缺少成交金额和订单编号。购买事件、跨日购买和 RF 是行为指标。高曝光低购买用户比率仅用于识别待核查对象，需额外证据解释原因。九天窗口不足以论证长期趋势、活动效果或因果关系。

## 项目职责

项目作者完成原版 Python、MySQL 和 Power BI 分析，负责 2.0 的需求、范围、方案决策和分阶段验收。Codex 协助实现升级代码、自动化验证、报表构建及发布准备。
