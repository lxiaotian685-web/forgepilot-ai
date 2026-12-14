# B3 多轮诊断与历史查询

前端先向知识服务 C 获取分析，核对证据后把一轮完整结果送到业务服务 B。
B 保存输入、结论、引用标识和快照，按当前登录组织和操作者记录历史。
接口不会调用模型，也不会替 C 验证证据原文或把补充回答写成设备实测值。

联调使用 `Authorization: Bearer <登录令牌>`。传输中的业务编号取自创建响应的
`id`，版本号在同一诊断下从 1 连续递增。以下均为虚构数据，示例响应只列关键字段。

| 方法与路径 | 最低角色 | 用途 |
| --- | --- | --- |
| `POST /api/v1/diagnoses` | technician | 新建诊断及第 1 版，返回 201 |
| `POST /api/v1/diagnoses/{id}/versions` | technician | 提交完整下一轮，返回 201 及版本详情 |
| `GET /api/v1/diagnoses/{id}/versions?page=1&pageSize=20` | viewer | 按版本号倒序分页，单页 1 至 100 条 |
| `GET /api/v1/diagnoses/{id}/versions/{version}` | viewer | 查询某一轮完整快照 |
| `POST /api/v1/diagnoses/{id}/dispatch` | technician | 核对版本并人工派发现场核验工单，返回 200 |

## 1. 保存初次分析

`POST /api/v1/diagnoses`

```json
{
  "deviceId": "AC-07",
  "question": "测点变化，需要补充什么？",
  "conclusion": "缺少现场读数",
  "riskLevel": "high",
  "evidence": {
    "diagnosisContext": {"measuringPoint": "outlet"},
    "sources": [{"id": "manual@1#p5", "page": 5}]
  },
  "analysis": {"status": "pending", "questions": [{"id": "q1"}]}
}
```

201 响应

```json
{"id":"DIAG-20261214-01","deviceId":"AC-07","status":"draft","version":1,"riskLevelCode":"high"}
```

已有客户端可以继续发送原字段。若未提供补充输入，B 会读取旧格式的
`evidence.diagnosisContext`。未提供引用 ID 时，B 尝试从
`evidence.sources[].id` 或 `analysis.sources[].id` 提取，保留首次出现的顺序。
没有标识时返回空数组，原始证据仍可查看。旧库的单轮诊断可直接作为第 1 版查询。
首次追加成功时，B 在同一事务中补存旧快照并写入新版本。

## 2. 追加现场回答与新分析

`POST /api/v1/diagnoses/DIAG-20261214-01/versions`

```json
{
  "parentVersion": 1,
  "question": "现场复测后有变化吗？",
  "inputs": {"answers": [{"id": "q1", "value": 52, "unit": "°C"}]},
  "evidenceIds": ["manual@2#p6", "sensor-1"],
  "evidence": {"sources": [{"id": "manual@2#p6", "page": 6}]},
  "analysis": {"status": "ok", "statements": [{"type": "pending"}]},
  "conclusion": "需核验测点位置",
  "modelSource": "test-c",
  "confidence": 81.5
}
```

201 响应与 `GET /api/v1/diagnoses/DIAG-20261214-01/versions/2` 返回相同快照。

```json
{
  "diagnosisId": "DIAG-20261214-01",
  "version": 2,
  "parentVersion": 1,
  "question": "现场复测后有变化吗？",
  "inputs": {"answers": [{"id": "q1", "value": 52, "unit": "°C"}]},
  "evidenceIds": ["manual@2#p6", "sensor-1"],
  "evidence": {"sources": [{"id": "manual@2#p6", "page": 6}]},
  "analysis": {"status": "ok", "statements": [{"type": "pending"}]},
  "conclusion": "需核验测点位置",
  "modelSource": "test-c",
  "confidence": 81.5,
  "riskLevelCode": "high",
  "riskLevel": "高",
  "createdBy": "00000000-0000-4000-8000-000000000102",
  "createdAt": "2026-12-14T03:16:00+00:00"
}
```

- 追加时必须发送 `parentVersion`、`question` 和 `conclusion`。父版必须是当前版本。
  我们用同一诊断的前一个连续版本号表示父版，第 1 版的父版为 `null`。
- `inputs` 保存问题 ID、回答或测点信息，`analysis` 保存 C 的结构化结果。两者均为可选 JSON 对象。
  `evidenceIds` 最多 200 项，每个标识 1 至 512 个字符。
- 若省略 `riskLevel`，首轮默认低风险，后续沿用上一轮。其他分析字段仅取本轮提交内容。
  设备与告警关系保持不变。请求顶层禁止传入组织、作者和额外字段。
- 诊断列表和详情继续展示当前版的结论，并返回 `version`。
  版本快照、当前诊断与 `diagnosis.version.create` 审计一起提交，失败时一起回滚。
  审计只记录版本变化和业务编号。

## 3. 查询历史并派单

`GET /api/v1/diagnoses/DIAG-20261214-01/versions?page=1&pageSize=2` 返回 200。
列表省略 `inputs`、`analysis` 和 `evidence`，对比两版时可分别读取对应版本详情。

```json
{
  "items": [
    {"version": 2, "parentVersion": 1, "conclusion": "需核验测点位置", "evidenceIds": ["manual@2#p6", "sensor-1"]},
    {"version": 1, "parentVersion": null, "conclusion": "缺少现场读数", "evidenceIds": ["manual@1#p5"]}
  ],
  "page": 1, "pageSize": 2, "total": 2, "totalPages": 1
}
```

`POST /api/v1/diagnoses/DIAG-20261214-01/dispatch`

```json
{"expectedVersion":2,"verificationItems":[{"name":"复测温度"}]}
```

200 响应

```json
{
  "diagnosis": {"id":"DIAG-20261214-01","version":2,"status":"draft"},
  "workOrder": {"id":"WO-20261214-01","status":"待处理","verificationItems":[{"name":"复测温度","attachmentRefs":[]}]}
}
```

建议发送用户正在查看的 `expectedVersion`，旧客户端省略时使用当前版本。
派单后版本冻结，即使工单退回、取消或归档也保留派单时的结论。重复派发返回已有工单。
只有主管验收完成后，原诊断才转为已确认。核验项的填写与验收规则见
[工单核验契约](work-order-verification.md)。

## 异常处理

父版过期、重复提交同一父版或派单前版本已变化时返回 409。

```json
{"error":{"code":"VERSION_CONFLICT","message":"诊断版本已变化，请刷新后重试","details":{"currentVersion":2}}}
```

前端应保留用户输入，读取最新详情，再由用户决定是否重新分析。

| HTTP | 错误码 | 条件 |
| --- | --- | --- |
| 401 | UNAUTHORIZED | 令牌缺失、无效或过期 |
| 403 | FORBIDDEN | 成员无有效组织权限，或只读角色尝试写入 |
| 404 | NOT_FOUND | 诊断或版本不存在，也适用于跨组织访问 |
| 409 | INVALID_STATE | 尝试给已派单、已确认或已拒绝的诊断追加版本 |
| 422 | VALIDATION_ERROR | 父版不是正整数、证据标识为空白、缺少必填项等 |
