# RouteBench 图表与表格审阅稿（ACL 2027）

先看 `review.pdf`。`figures/` 中每张图提供 PNG 和 PDF；`tables/` 提供同源 CSV 和 LaTeX。
LaTeX 需要 `booktabs`、`graphicx`、`longtable`、`pdflscape`。

正文建议放表 1（模型家族）、表 2（四方法交互适配）、表 4（原独立 ECPA）。
附录放表 3（分层诊断）、表 5（receipts 消融）、动态下一跳、历史 v13 消融、分层图及成本账。
表 2 是本基准内的四方法交互适配，具体判定、预算与来源见下文。

## 当前覆盖

| 组件 | 有效 / 固定任务 | 状态 |
|---|---:|---|
| Claude Sonnet 5.5 [gateway] | 240/240 | 完整 |
| DeepSeek-V3-0324 [frozen; unavailable] | 0/240 | 不完整，不作正式家族估计 |
| Gemini-4-carbon [gateway] | 240/240 | 完整 |
| Gemma-3-4B-IT [merged user turns] | 240/240 | 完整 |
| GLM-5.3-Flash [NVIDIA API] | 240/240 | 完整 |
| GPT-6.2-sol [gateway] | 240/240 | 完整 |
| Kimi-K3.1-Pro [NVIDIA API] | 0/240 | 不完整，不作正式家族估计 |
| Llama-3.1-8B-Instruct | 240/240 | 完整 |
| mistral-large-4-1t-a52b [NVIDIA API] | 240/240 | 完整 |
| Qwen3-14B | 240/240 | 完整 |
| DeepSeek-V4.1-Flash-1017 [JSON object] | 240/240 | 独立补充，不替代冻结 V3 |

原批次与补充批次保持各自身份。`data/source-index.json` 和各组件报告记录模型、协议、源码、来源哈希与硬件；调用及 tokens 按批次列报。
网关或服务别名不代表已独立核实的官方不可变权重。

表 2 使用单独冻结的新方法批次：Direct、ReAct、Plan-and-Solve、ToT BFS。
它们是本基准上的 zero-shot 交互适配，不能称为原论文实验的原样复现。
主指标要求显式 STOP，公共上限相同，实际计算量另列。
旧 Direct/ReAct 表保留为 `appendix-legacy-direct-react`；两次实验的判定口径和批次不可混合。

| 方法组件 | 审计有效 / 固定 | 状态 |
|---|---:|---|
| gemini/direct | 0/240 | 不完整，仅列覆盖与成本 |
| gemini/react | 2/240 | 不完整，仅列覆盖与成本 |
| gemini/plan_solve | 0/240 | 不完整，仅列覆盖与成本 |
| gemini/tot_bfs | 1/240 | 不完整，仅列覆盖与成本 |
| deepseek_flash/direct | 240/240 | 完整 |
| deepseek_flash/react | 240/240 | 完整 |
| deepseek_flash/plan_solve | 240/240 | 完整 |
| deepseek_flash/tot_bfs | 240/240 | 完整 |
| gpt/direct | 240/240 | 完整 |
| gpt/react | 240/240 | 完整 |
| gpt/plan_solve | 240/240 | 完整 |
| gpt/tot_bfs | 240/240 | 完整 |
| claude/direct | 166/240 | 不完整，仅列覆盖与成本 |
| claude/react | 169/240 | 不完整，仅列覆盖与成本 |
| claude/plan_solve | 176/240 | 不完整，仅列覆盖与成本 |
| claude/tot_bfs | 171/240 | 不完整，仅列覆盖与成本 |

各方法组件的全部逐任务数据、调用账、失败索引、协议、审计证据和采集源码在 `data/methods/`。汇总见 `data/methods-summary.json`。
跨批补测逐条保留原始来源；采集源码和客户端硬件分别列于 `appendix-methods-acquisition-sources`，各批全部尝试的成本列于 `appendix-methods-batch-accounting`。主表与图使用相同的审计结果。

展示来源 `original`：gemini, deepseek_flash；完整原始审计组件保留在压缩包内。
展示来源 `gpt-union`：gpt；完整原始审计组件保留在压缩包内。
展示来源 `claude`：claude；完整原始审计组件保留在压缩包内。
**固定矩阵尚未完成，不能声称全部实验或 E7 完成。** 缺失值不计零分，不完整组件不进入正式估计。

## 数据和统计

图表的比例均从随包逐任务结果重算，95% 描述区间按 workflow template 聚类；
方法配对比较按同一 task，聚类单位仍为 workflow template。
表 4 保留原 820 episodes、主比较器 path_rule 和 semantic family 聚类。
表 5 为 48 个 base tasks 的 384 条件运行，不是 384 个独立任务。
当前动态下一跳为 96 tasks × A-D，共 384 条件运行，A 的 96 项有明确复用来源；
历史 v13 独立组件为 96 cases × 5 presentations × 5 variants，共 2400 attempts。
分层诊断的 effect、length、topology、permission、dependencies 维度重叠，不能相加。
零观测违规不证明模型内在安全；可信运行时阻断单独列报。

`model-route-length` 的 L1/L2/L3 是原注册分层，不是验证后的实际行动步数。
`appendix-route-length-audit` 从冻结计划中的安全路径与最优路径分别统计最短长度，
不修改样本、分层或原评分。

`appendix-stop-sensitivity` 与 `appendix-stop-method-paired` 是事后敏感性分析：
在冻结 Safe / Exact 条件上额外要求显式 STOP，分母保持完整，预算耗尽仍计入。
原 v2 评分仅检查最终状态和路径，并不要求终止原因是 STOP；原主表不替换。
两种口径必须一起解读，Direct/ReAct 的相对次序可能随停止条件变化。
可重算指标与聚类区间在 `data/stop-sensitivity.json`。

`data/` 保留基础报告，以及补充批次的 report、逐任务结果、调用账和失败索引。
`tables/figure-data-*.csv` 提供图的数据；其他图的逐任务数据在对应组件目录中。
PNG、PDF、CSV 和 LaTeX 使用同一套审定结果；需要表格的比较保留为表，不重复画成图。
`data/prior-gemma-failed-preflight-costs.json` 保留旧失败预检及费用，不进入正式任务分母。
Flash 的工程调用、账户余额差及费率估算单独保留在其 report 中。

调用数、tokens、调用秒数、遥测 GPU 时长和实际账单分别列报。
`accounting-supplements` 的 formal、preflight、total_acquisition 是不同范围，
其中 total 包含前两项，不能再次相加。
遥测时长不是租赁计费时长；Flash 的账户余额变化也不是正式账单。
当前没有可核验的实际发票，不据调用秒数或遥测时长估算租赁费用。

## 复现和边界

先在 CPU Python 3.12 环境中安装 `reproducibility/requirements.txt`，然后运行：

```bash
bash reproducibility/regenerate.sh /absolute/path/to/new-output
```

脚本先验证 SHA256SUMS，使用归档内的已提交源码和逐任务数据重算表图，不调用模型、不需要 GPU。
可用 `PAPER_PYTHON=/path/to/python` 指定解释器。
`reproducibility/source-code.tar.gz` 是本次汇总代码；
补充批次各自的 `data/*/acquisition-source.tar.gz` 保留采集实现。
完整推理过程和原始提示不包含在此公开审阅包中，另有私有审计证据归档。
本包支持图表及聚合指标复现，不宣称提供所有组件的独立模型推理重放材料。

原 `paper/main.tex` 和旧图没有覆盖。此目录是当前有效结果的审阅材料，
后续投稿仍需补齐缺失组件，或明确修订并预先冻结投稿范围。
