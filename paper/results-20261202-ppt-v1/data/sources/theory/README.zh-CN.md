# 理论证据复核补充材料（2026-12-02 v2）

本包是曝光后的探索性统计复核，不是新一轮全量评测或完整 E7 验收。
固定评分保留，新增安全前缀最优仅作为敏感性分析。负结果全部保留。

- `data/routes`：Flash、GPT 各 960 坐标和 Claude 小批量 96 坐标，合计 2,016；逐坐标保留原协议和结果/场景摘要。
- `data/review`：逐路线机制分解；3 张图均有 PNG/PDF，2 组表均有 CSV/LaTeX。
- `data/receipts-observed`：既有 384 个模型 episode，48 个基任务；四格每臂 48 episode。报告首动作、冗余验证与全部配对指标及案例/工作流族聚类区间。
- `data/receipts-scripted`：模拟器脚本反事实诊断，不是模型结果，与上述模型分母分开。
- `data/methods`：Flash/GPT 每方法 240 任务的既有终止机制诊断；图表从已封存聚合量复绘。
- `THEORY_REVIEW.zh-CN.md`：支持、不支持及尚不能判断的主张和局限。
- `source.tar.gz`：干净 Git 检查点的代码、固定场景与测试，不含 Git 元数据、密钥或私有原始请求/回答。

Gemini 固定小批量仅完成 39/96，因网关 HTTP 401（令牌无效）中止，未纳入本版本；不按部分结果估计整体效果，也不自动扩量。
Claude 24 任务/方法与其他家族 240 任务/方法分别报告，不做相同分母的家族排名。
网关模型别名尚缺官方不可变权重核验；实际账单不可用时不以估算冒充。
原 paper v4 的完整图表包另行保留，本包只补充理论机制审查，不覆盖缺失阶段。

## CPU 离线复现

Python 3.12 或 3.13：先在独立环境安装 `requirements-cpu.txt`。
随后执行 `PYTHON_BIN=/path/to/python bash reproduce.sh /absolute/path/to/new-output`。
无需 GPU、API、密钥或 Git；数据封印先核验，再重算统计、穷举脚本策略和绘图。
一键入口重算并逐字节核验 10 组 CSV/LaTeX；另 1 组 routes 表从封存 report 重绘并单独逐字节核验，详见 VALIDATION.json。PDF 时间元数据不要求字节一致。
这是公开统计复现，不替代私有原始模型记录的可信运行时回放。

所有表、图和数据列入 SHA256SUMS。`VALIDATION.json` 记录独立解包复现和排版核验。
