# 国赛阶段 AI 服务质量评测报告（C5）

- 日期：2026-12-14
- 分支：`task/c-r9-national-ai`
- 服务：`services/knowledge`
- 评测集：`evaluation/national_eval_set.json`（35 条，均为虚构演示数据）
- 评测脚本：`scripts/evaluate_national.py`
- 原则：只读分析与离线评测；不部署 Cloud Run，不合并 main，不使用真实企业资料。

> 本报告为**离线自动化评测**：使用确定性 MockLLM、`_TimeoutLLM` 与作用域设备提供方模拟超时、未授权等失败路径。
> 线上真实 DeepSeek 调用此前已验证（服务端密钥、虚构资料）；本轮离线评测未重新调用线上模型，也未做人工逐条评分。
> 不得将本报告自动指标表述为人工验收或企业现场诊断结论。

## 1. 评测命令

```powershell
cd services/knowledge
.\.venv\Scripts\python.exe -m scripts.evaluate_national
```

## 2. 模型与数据配置

| 项目 | 配置 |
|---|---|
| 生成模型 | `MockLLM`（确定性 Mock，`is_mock=true`） |
| 超时模拟 | `_TimeoutLLM` 抛出 `LLMError("模型调用超时")` |
| 越权模拟 | `ScopedDeviceProvider` 拒绝非本组织身份，返回 `device_unauthorized` |
| 证据不足模拟 | `_NoFactLLM` 只返回无引用的推断语句 |
| 设备事实 | `StaticDeviceProvider`（离线演示设备目录） |
| 知识文档 | `data/demo_docs/*` + 版本 2.0 文档 + 重复证据测试文档（均为虚构） |
| 检索 | BM25，按组织/设备型号/版本过滤，`top_k=5`，去重维度含组织、版本、型号与规范化文本 |
| 引导证据门槛 | `GUIDED_MIN_TOKEN_COVERAGE=0.2` |

## 3. 样本量与类别分布

样本量：**35**（脚本要求 ≥ 30）。

| 类别 | 数量 | 说明 |
|---|---|---|
| `normal` | 9 | 正常可答问题，含检索期望标题/页码 |
| `model_mismatch` | 3 | 传入型号与设备事实不符 |
| `old_version` | 5 | 版本隔离（1.0 / 2.0 / 不存在版本 9.9） |
| `duplicate_evidence` | 4 | 20 条高分重复片段 + 6 条不同证据 |
| `no_answer` | 4 | 知识库无答案问题（含词面弱碰撞） |
| `timeout` | 3 | 模型超时 |
| `unauthorized` | 3 | 跨组织越权读取设备 |
| `insufficient_evidence` | 2 | 模型无可核实事实 |
| `missing_context` | 2 | 缺少必答现场信息 |

## 4. 对比系统

1. `plain_qa`（普通问答）：不检索、不校验引用，始终返回 `ok`。
2. `existing_rag`（现有 RAG）：`RAGService.diagnose`，含检索、引用校验与失败降级。
3. `enhanced_guided`（本轮增强）：`GuidedDiagnosisService`，在现有 RAG 上增加必答追问、证据词项覆盖率门槛、`equipment_model` 引用定位校验与 `needs_input` / `needs_verification` 状态。

## 5. 实测结果（自动指标）

| 自动指标 | plain_qa | existing_rag | enhanced_guided |
|---|---|---|---|
| 引用准确率（可答样本） | 0.0% | 100.0% | 100.0% |
| 检索命中率（期望文档+页码） | 0.0% | 100.0% | 100.0% |
| 拒答表现（应拒答样本正确非 ok） | 0.0% | 72.2% | 100.0% |
| 误答率（应拒答样本返回 ok） | 100.0% | 27.8% | 0.0% |
| 版本隔离 | 0.0% | 100.0% | 100.0% |
| 去重（重复证据样本无重复片段） | 0.0% | 100.0% | 100.0% |
| 平均延迟（ms，离线本地） | 0.001 | 0.354 | 0.415 |
| 状态分布 | ok=35 | ok=22, no_answer=4, model_mismatch=3, model_unavailable=3, device_unauthorized=3 | ok=17, needs_verification=7, model_unavailable=3, model_mismatch=3, device_unauthorized=3, needs_input=2 |
| 失败样例数 | 35 | 5 | 0 |

说明：

- **引用准确率**：可答样本中，`status=ok`、至少存在一条 `fact`、所有 `fact.source_ids` 均落在本次 `sources` 内，且每条 `source` 都能通过组织范围的引用回查接口解析。
- **拒答表现**：应拒答样本中状态不为 `ok` 的占比；`needs_input`、`needs_verification`、`no_answer`、`model_unavailable`、`model_mismatch`、`device_unauthorized` 均视为正确未成功作答。
- **延迟**：单机离线运行耗时，仅用于同环境相对比较，不代表线上真实模型延迟。

## 6. 失败样例

- `existing_rag` 失败 5 条：
  - `noanswer-p102-welding`、`noanswer-cnc04-paint`、`noanswer-ac07-nuclear`：问题与文档存在个别词面重合（如「泵体」「机床」「冷却」），BM25 仍返回弱相关片段并生成 `ok`。
  - `missing-context-ac07`、`missing-context-p102`：缺少运行工况/测点/异常描述时仍直接作答，没有先追问。
- `enhanced_guided` 失败 0 条：上述弱相关证据被词项覆盖率门槛拦截为 `needs_verification`，缺现场信息被拦截为 `needs_input`。

## 7. 自动指标与人工评分分开说明

- **自动指标**：由 `scripts/evaluate_national.py` 产出，可用固定数据与命令复现，见第 5 节。
- **人工评分**：本轮**未执行**人工逐条评分。若后续开展人工评审，建议单独记录：逐条是否引用正确、是否建议安全、是否应拒答，并保留评委与评分表；人工评分不得与自动指标混写，也不得由自动指标替代。

## 8. 回归结果

```text
pytest: 167 passed
ruff: All checks passed
评测脚本: 35 条样本，三类系统对比完成，enhanced_guided 失败样例 0 条
```

## 9. 已知边界

- 评测使用确定性 MockLLM 与模拟失败路径，不代表真实 DeepSeek 的语义质量、时延或成本；线上真实 DeepSeek 曾单独验证，本轮未重新调用。
- 检索仍为 BM25，语义近义或隐喻表达可能漏检；本轮通过词项覆盖率门槛降低弱相关误答，但不等于语义理解。
- 图片辅助报修（C4）默认禁用；未配置视觉模型时不会用文本模型冒充图片识别，本评测未覆盖真实视觉模型效果。
- 真实企业授权资料尚未取得，所有样本与文档均为虚构数据。
