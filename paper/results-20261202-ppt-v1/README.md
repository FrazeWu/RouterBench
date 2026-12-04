# RouteBench 最新结果：PPT 展示包（2026-12-02）

先打开 `RouteBench-main-results.pptx`：16 页主结果。
`RouteBench-results.pptx`：全部 37 页，附录在后。
`RouteBench-results-review.pdf`：合并审阅 PDF。`index.html`：可筛选图集。

所有图、表均为 3840 × 2160 PNG 和单页 PDF，16:9 白底、大字号。
表格是直接绘制的 PNG，不是 LaTeX 截图。PPTX 使用整页图片，数据不作为可编辑 PowerPoint 对象。
`page-data/` 每页对应 CSV；`manifest.json` 将每页映射到来源与说明；`data/sources/` 保留全部公开聚合、任务结果及账本数据。

## 分母与结果边界

- 家族主结果：9 个已完整组件，各 240 任务；原冻结家族指标不额外要求 STOP。
- Flash 为独立补充，不替换冻结 DeepSeek-V3。冻结 V3 / Kimi 缺失。
- 完整四方法：Flash、GPT，各方法 240 任务，主指标显式要求 STOP；workflow 聚类区间。
- 最新 Neon、Claude：分别 24 个固定任务 × 4 方法，独立试验性批次，14 个 workflow 聚类；不补入旧完整矩阵。
- ECPA：原独立 820 episodes，保留 path_rule、seed-29 LoRA，semantic-family 聚类。
- 当前动态：96 任务 × A–D = 384 条件运行；不声称 A–E 完整。历史 v13 的 2,400 次尝试独立列报。
- Receipts：48 个 base tasks 的 384 条件 episodes；脚本控制为 simulator runs，单独列报。
- 分层维度重叠，不能相加。名义 L1/L2/L3 不是实际最优动作深度。
- 零观测违规和零宽区间不证明安全 / 等效。实际账单不可得，GPU 遥测不等于租赁计费时长。
- 原固定矩阵仍未全部完成，不宣称全部实验或完整 E7 完成。本次只整理可用结果，没有新增模型调用。

## 重画

```bash
python -m pip install -r reproducibility/requirements.txt
python reproducibility/render_ppt_results.py --input . --output ../redrawn-ppt
```

程序先校验所有输入数据 SHA256，再用相同数据绘制图表。无需 API、GPU 或私有提示。
`assets/` 为 Noto Sans CJK SC 字体及 SIL OFL 许可证。
`SHA256SUMS` 用于校验交付文件；`data/source-files.json` 保留来源路径与原文件摘要。
原路径仅为来源索引；重画使用包内相对路径，不依赖原主机。
