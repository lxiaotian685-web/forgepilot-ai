# 国赛阶段 AI 服务接口契约（C1–C5）

- 分支：`task/c-r9-national-ai`
- 目录：`services/knowledge/`
- 状态：C 侧契约初稿，供 A 接线与 B 对接审查；路径和字段以审查后的 OpenAPI 为准。
- 兼容性：仅新增可选字段与新增接口；不修改现有 `/api/v1/chat`、`/api/v1/search` 的成功响应结构语义（`sources` 增加 `equipment_model` 字段，为向后兼容的新增字段）。

## 0. 共同约定

- 鉴权与组织隔离沿用现有机制：演示模式 `X-Organization-Id` / `X-User-Id`，生产模式 Bearer 令牌 + `C_IDENTITY_API_BASE_URL`；跨组织资源一律 404。
- 组织与操作人不能由客户端在请求体中指定；新增接口均依赖 `get_request_context`。
- AI 只读查询与生成建议，不直接写工单；写操作仍走 B 服务与人工确认。
- 错误沿用 FastAPI/K服务现有格式：`{"detail": "..."}`（参数校验 422 为统一校验错误结构）。

## 1. C1/C3 引导式诊断与多轮分析

`POST /api/v1/diagnosis/guided`

### 1.1 请求

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `device_id` | string | 是 | 设备编号，最长 100 |
| `question` | string | 是 | 现场问题，最长 2000 |
| `equipment_model` | string | 否 | 传入后会与设备事实校验，不一致返回 `model_mismatch` |
| `version` | string | 否 | 文档版本过滤 |
| `sampled_at` / `measurement_point` / `operating_mode` | string | 否 | 现场上下文，与 `/chat` 一致 |
| `answers` | array | 否 | 对上一轮问题的回答 |
| `new_measurements` | array | 否 | 新增现场测点 `{name, value, unit?}`，最多 20 项 |
| `parent_analysis_id` | string | 否 | 上一轮 `analysis_id`，用于保留旧版本关联 |
| `revision` | int | 否 | 版本号，默认 1，范围 1–1000 |

`answers` 项：`{"question_id": "...", "value": ...}`。`value` 按问题 `answer_type` 校验：
`text` 非空字符串；`single_choice` 必须是 `options` 之一；`number` 有限数字；`boolean` 布尔值。

### 1.2 稳定问题定义

问题 ID 固定，前端可用于引导问答与回填：

| 问题 ID | answer_type | 必答 | 选项 | 说明 |
|---|---|---|---|---|
| `operating_mode` | `single_choice` | 是 | 空载 / 加载 / 启停 / 未知 | 异常发生时运行工况 |
| `measurement_point` | `text` | 是 | - | 异常测点位置与单位 |
| `symptom_detail` | `text` | 是 | - | 具体异常现象或报警信息 |
| `recent_maintenance` | `text` | 否 | - | 近期检修、换件或参数调整 |
| `missing_evidence` | `text` | 否 | - | 证据不足时提示补充或上传资料 |

每个问题返回 `{id, prompt, reason, answer_type, required, options}`；ID 与选项稳定不变。
若请求已直接提供 `operating_mode` / `measurement_point`，对应问题不再重复询问。
未确认的补充回答只作为人工上下文写入 `input_snapshot` 与模型提示，不会自动变成 `fact` 证据。

`missing_evidence` 仅在 `needs_verification` 时返回，并与其他问题使用同一套回答校验：
用户可以在 `answers` 中提交 `{"question_id": "missing_evidence", "value": "..."}` 文本说明（作为人工上下文，不会自动成为事实证据），再次提交不会返回 422。
真正的证据补充仍通过 `/api/v1/documents/ingest` 或 `/api/v1/documents/upload` 上传匹配资料；上传后携带原必答答案重新提交同一请求即可继续分析。

### 1.3 状态

- `needs_input`：必答问题尚未回答，返回问题清单；不调用模型生成结论。
- `needs_verification`：完成问答但知识库缺少足够相关证据（词项覆盖率低于 `GUIDED_MIN_TOKEN_COVERAGE`，默认 0.2），或模型没有给出可核实事实；返回 `missing_evidence` 问题与待核验提示。
- `ok`：通过引用校验的结构化诊断。
- `model_unavailable`：模型超时、未配置或返回异常，保留检索证据。
- `device_not_found` / `device_unauthorized` / `device_unavailable` / `device_mismatch` / `no_knowledge` / `model_mismatch`：设备与型号校验失败，沿用 `/chat` 的 HTTP 状态映射（404/403/503/502，其余 200 由客户端检查 `status`）。
- 回答校验失败（未知问题 ID、重复回答、类型/选项不符）返回 422。

### 1.4 响应

在 `/chat` 响应字段（`answer`、`summary`、`statements`、`sources`、`conflicts`、`verification_suggestions`、`is_mock`、`device_source`、`is_demo`、`model_provider`、`model_name`、`input_tokens`、`output_tokens`、`total_tokens`）基础上新增：

| 字段 | 说明 |
|---|---|
| `analysis_id` | C 生成的分析快照 ID（UUID），供 B 持久化与关联 |
| `parent_analysis_id` | 上一轮分析 ID（可为空） |
| `revision` | 本轮版本号，回显请求值 |
| `status` | 见 1.3 |
| `questions` | 本轮剩余问题/待补充问题（稳定 ID） |
| `answered_questions` | 本轮已接收的 `answers` |
| `evidence_snapshot` | 支撑证据快照，字段与 `sources` 一致 |
| `input_snapshot` | `{question, sampled_at, measurement_point, operating_mode, answers, new_measurements}` |

**C ↔ B 交接**：C 只负责生成分析；B 保存事实与历史。建议 B 以 `analysis_id` 为主键、`parent_analysis_id` 建父子关联、`revision` 排序，并保存 `input_snapshot`、`evidence_snapshot`（含稳定引用 ID）、`statements`、`status`、模型与 Token 信息。

### 1.5 请求/响应示例

成功：

```json
POST /api/v1/diagnosis/guided
{
  "device_id": "AC-07",
  "question": "排气温度过高怎么排查？",
  "equipment_model": "compressor-002",
  "version": "1.0",
  "answers": [
    {"question_id": "operating_mode", "value": "加载"},
    {"question_id": "measurement_point", "value": "排气端 温度 °C"},
    {"question_id": "symptom_detail", "value": "排气温度持续偏高"}
  ],
  "new_measurements": [{"name": "temperature", "value": 88.5, "unit": "°C"}],
  "parent_analysis_id": "analysis-v1",
  "revision": 2
}
```

```json
{
  "device_id": "AC-07",
  "analysis_id": "9f3c...",
  "parent_analysis_id": "analysis-v1",
  "revision": 2,
  "status": "ok",
  "questions": [{"id": "recent_maintenance", "required": false, "...": "..."}],
  "sources": [
    {
      "id": "doc@1.0#p2c0",
      "document_id": "doc",
      "equipment_model": "compressor-002",
      "version": "1.0",
      "title": "空压机维修规范",
      "page": 2,
      "chunk_index": 0,
      "snippet": "……",
      "score": 8.2794
    }
  ],
  "statements": [{"type": "fact", "text": "……", "source_ids": ["doc@1.0#p2c0"]}],
  "input_snapshot": {"question": "...", "answers": {"operating_mode": "加载"}, "...": "..."},
  "evidence_snapshot": [{"...": "与 sources 一致"}]
}
```

（示例中的 `...` 表示省略，其余字段与 `/chat` 响应一致。）

缺失现场信息（`needs_input`）：

```json
POST /api/v1/diagnosis/guided
{"device_id": "AC-07", "question": "排气温度过高怎么排查？"}
```

```json
{
  "status": "needs_input",
  "analysis_id": "...",
  "questions": [
    {"id": "operating_mode", "answer_type": "single_choice", "required": true, "reason": "...", "prompt": "...", "options": ["空载", "加载", "启停", "未知"]},
    {"id": "measurement_point", "answer_type": "text", "required": true, "reason": "...", "prompt": "...", "options": []},
    {"id": "symptom_detail", "answer_type": "text", "required": true, "reason": "...", "prompt": "...", "options": []},
    {"id": "recent_maintenance", "answer_type": "text", "required": false, "reason": "...", "prompt": "...", "options": []}
  ],
  "statements": [{"type": "pending", "text": "缺少必要现场信息，尚未生成诊断结论。", "source_ids": []}]
}
```

无证据（`needs_verification`）：`status=needs_verification`，`sources=[]`，`questions` 包含 `missing_evidence`。

模型超时或未配置（`model_unavailable`）：状态 `model_unavailable`，`sources` 保留检索证据，`statements` 含文档事实与待确认提示。
HTTP 200，客户端必须检查 `status`。

设备鉴权/不存在的 HTTP 映射：

- 设备不存在：HTTP 404，`status=device_not_found`
- 无权限资产：HTTP 403，`status=device_unauthorized`
- 设备服务超时/异常：HTTP 503，`status=device_unavailable`

参数错误示例：未知问题 ID 或非法选项返回 HTTP 422。

## 2. C2 证据定位

### 2.1 统一引用字段

所有 `Evidence`（`/search`、`/chat`、`/diagnosis/guided` 的 `sources`/`evidence_snapshot`）统一包含：

`id`、`document_id`、`organization_id`、`equipment_model`、`version`、`title`、`page`、`chunk_index`、`snippet`、`score`。

- 引用 ID 格式 `"{document_id}@{version}#p{page}c{chunk_index}"`。
- 页码未知时 `page` 返回 `null`，不编造。

### 2.2 引用回查接口

`GET /api/v1/documents/{document_id}/chunks/{chunk_index}`

成功 200：

```json
{
  "id": "doc@1.0#p2c0",
  "document_id": "doc",
  "equipment_model": "compressor-002",
  "version": "1.0",
  "title": "空压机维修规范",
  "page": 2,
  "chunk_index": 0,
  "snippet": "……"
}
```

错误：

- 跨组织文档 → 404（不泄漏存在性）
- 不存在的分块 → 404
- 未通过鉴权 → 401（`C_REQUIRE_AUTH=true` 或生产模式）

`GET /api/v1/documents/{document_id}` 继续校验当前组织访问权。

## 3. C4 图片辅助报修

`POST /api/v1/images/extract-repair-fields`（`multipart/form-data`）

| 字段 | 必填 | 说明 |
|---|---|---|
| `file` | 是 | PNG / JPG / JPEG / WEBP，单文件受 `MAX_IMAGE_BYTES`（默认 5MB）限制 |

成功 200：

```json
{
  "status": "ok",
  "provider": "openai-vision",
  "is_mock": false,
  "candidates": [
    {"field": "equipment_model", "value": "GX11", "source": "vision:模型名", "requires_confirmation": true},
    {"field": "alarm_code", "value": "A-101", "source": "vision:模型名", "requires_confirmation": true}
  ],
  "requires_human_confirmation": true,
  "notes": "图片识别结果仅作为候选字段，必须人工确认后才能使用。"
}
```

错误与降级：

- 503：图片识别能力未配置或已禁用（默认 `VISION_PROVIDER=disabled`）；不会用普通文本 LLM 冒充图片识别。
- 503：已配置视觉服务超时/失败/返回非法结构。
- 415：扩展名不支持或文件内容不是有效图片。
- 413：超过 `MAX_IMAGE_BYTES`。
- 422：文件为空。
- 401：生产模式或 `C_REQUIRE_AUTH=true` 时缺少身份。

适配层：`app/vision/` 提供 `BaseVisionExtractor`、默认 `DisabledVisionExtractor`、测试用 `MockVisionExtractor`、OpenAI 兼容视觉 `OpenAIVisionExtractor`；通过 `VISION_PROVIDER` 替换。所有候选字段固定 `requires_confirmation=true`，前端需允许识别失败后手工填写。

## 4. C5 固定评测集

- 数据集：`evaluation/national_eval_set.json`，35 条，覆盖 `normal`、`model_mismatch`、`old_version`、`duplicate_evidence`、`no_answer`、`timeout`、`unauthorized`、`insufficient_evidence`、`missing_context`。
- 评测脚本：`scripts/evaluate_national.py`（对比 `plain_qa`、`existing_rag`、`enhanced_guided`）。
- 报告：`docs/national-quality-report.md`（命令、配置、样本量、自动指标、失败样例、人工评分说明与边界）。

```powershell
cd services/knowledge
.\.venv\Scripts\python.exe -m scripts.evaluate_national
```

## 5. 配置项（新增）

```text
GUIDED_MIN_TOKEN_COVERAGE=0.2
MAX_IMAGE_BYTES=5000000
VISION_PROVIDER=disabled
VISION_API_KEY=
VISION_BASE_URL=
VISION_MODEL=
VISION_TIMEOUT=30
```

## 6. 依赖、迁移与回退

- 无新增第三方依赖（复用现有 `fastapi`、`pydantic`、`httpx`、`python-multipart`）。
- 无数据库迁移：C 侧知识库仍为 JSON 持久化；B 的分析持久化由 B 设计迁移。
- 回退：本分支仅新增接口与可选字段；回退代码不会破坏已有 `/chat`、`/search`、文档上传数据。图片识别默认禁用，不配置即无外部调用。
