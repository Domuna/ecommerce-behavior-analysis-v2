# SQL

[独立快照表结构](phase02b_schema.sql) 定义写入目标。[新版指标 SQL](phase03/) 以 `complete` 样本快照为前提，在只读账号中运行参数化查询。[指标字典](../docs/METRIC_DICTIONARY.md) 给出每项结果的分子、分母、粒度、时间及边界。

见 [分析运行器](../ecommerce_behavior/analysis/runner.py) 的快照校验、参数和导出方式。[合成数据验证](../ecommerce_behavior/analysis/synthetic.py) 使用独立的小型数据覆盖指标边界。公开演示直接使用内置人工合成聚合结果。
