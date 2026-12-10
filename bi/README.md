# Power BI

使用 Power BI Desktop 打开 [演示 PBIX](../demo/ecommerce_behavior_demo.pbix)，点击主页「刷新」。模型内置人工合成聚合数据，无需外部连接。

```powershell
& '.\.venv\Scripts\python.exe' bi/build_public_demo.py --out data/v2/demo-bi
```

打开输出的 `project/ecommerce_behavior_demo.pbip`，刷新后可另存为 PBIX。将输出的 `DEMO_CHECKS.dax` 放到 Desktop 的 DAX 查询视图运行，检查七项指标和筛选语义。[聚合输入与测试查询](../demo/)

[phase04_model.py](phase04_model.py) 定义 Power Query、表关系和显式 DAX，[phase04_pages.py](phase04_pages.py) 生成三页布局与视觉交互，[build_public_demo.py](build_public_demo.py) 替换合成数据及标识。[build_phase04.py](build_phase04.py) 为持有已校验历史导出的本地环境保留真实报表构建入口。
