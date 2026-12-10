# 工程架构

```mermaid
flowchart LR
    Z["本地原始 ZIP"] --> Q["流式校验 · 北京窗口 · 磁盘分区去重"]
    Q --> A["全量基础汇总"]
    Q --> H["SHA-256 抽取 5% 用户"]
    H --> P["版本化 Parquet"]
    P --> M["MySQL 快照 · 事务加载"]
    M --> S["只读 SQL · 八类分析"]
    A --> B["Power BI · 三页聚合模型"]
    S --> B
    S --> O["运营证据 · 离线 Mock"]
    F["人工合成聚合数据"] --> D["独立演示 PBIX / Mock 报告"]
```

| 环节 | 主要位置 | 输出及边界 |
| --- | --- | --- |
| 数据质量、去重与抽样 | [data_prep](../ecommerce_behavior/data_prep/) | 全量基础汇总和用户样本 Parquet 各有范围标识 |
| 快照加载 | [sample.py](../ecommerce_behavior/db_prep/sample.py)、[建表 SQL](../sql/phase02b_schema.sql) | 事务、唯一键、批次状态共同保证可验证的续载 |
| 数据分析 | [业务 SQL](../sql/phase03/)、[指标字典](METRIC_DICTIONARY.md) | 同一已完成快照。日粒度与整窗粒度各自计算 |
| 报表 | [BI 构建](../bi/) | Power Query、显式 DAX、维度和页面交互 |
| 运营分析 | [ops_analysis](../ecommerce_behavior/ops_analysis/) | 聚合证据、事实校验、测试假设、行动和指标 |
| 公开演示 | [演示材料](../demo/) | 独立合成聚合报表及离线运营样例 |
