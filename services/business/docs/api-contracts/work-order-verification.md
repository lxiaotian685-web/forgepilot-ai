# B2 工单核验、退回与归档

请求使用 `Authorization: Bearer <登录令牌>`。服务端从登录信息读取组织和操作人。
以下示例使用虚构数据，响应只展示相关字段。工单路径中的 `{id}` 取创建响应的业务编号。

## 状态与权限

| 操作 | 可执行角色 | 状态变化与要求 |
| --- | --- | --- |
| 查询 | 当前组织有效成员 | 支持状态、设备、负责人及归档筛选 |
| 直接建单、指派和排期 | manager 及以上 | 新单为待处理。负责人须在岗且至少为 technician |
| 开始处理 | 本人接单的 technician 或主管 | 待处理 → 处理中 |
| 回填、提交 | 本人接单的 technician 或主管 | 处理中 → 待验收。每个核验项均须有 `result` |
| 退回补充 | manager 及以上 | 待验收 → 处理中。有核验项时必须写 `returnReason` |
| 验收通过 | manager 及以上 | 待验收 → 已完成。必须写 `actionTaken` |
| 取消误建 | manager 及以上 | 待处理或处理中 → 已取消。必须写 `cancelReason` |
| 归档 | manager 及以上 | 仅已完成或已取消可归档，保留原状态和关闭时间 |

状态可提交中文标签或 `pending`、`processing`、`verifying`、`completed`、
`cancelled`，响应使用中文标签。技师只能更新本人工单的 `status` 与
`verificationItems`。待验收时不能改写核验项，须先由主管退回。

## 1. 创建工单

主管调用 `POST /api/v1/work-orders`。

```json
{
  "title": "复核测点",
  "deviceId": "AC-07",
  "ownerId": "00000000-0000-4000-8000-000000000102",
  "verificationItems": [{"name": "驱动端振动"}]
}
```

201 响应

```json
{
  "id": "WO-20261214-01",
  "status": "待处理",
  "verificationItems": [{"name": "驱动端振动", "attachmentRefs": []}],
  "archived": false,
  "archivedAt": null
}
```

如填写 `plannedStartAt`，还需提交 `dueAt`，结束日期不得早于开始日期。
直接建单关联的 `diagnosisId` 必须属于同设备、已确认且尚未建单。
从草稿诊断派发现场核验任务时，由 technician 及以上调用
[`POST /api/v1/diagnoses/{id}/dispatch`](diagnosis-versions.md)，可传同格式的核验项。

## 2. 回填、退回和重新提交

以下操作分别调用 `PATCH /api/v1/work-orders/WO-20261214-01`，成功均返回 200 和更新后的工单。

1. 技师发送 `{"status":"processing"}` 开始处理。
2. 技师回填并提交验收。若要先保存填写进度，省略 `status`，完成后单独发送 `{"status":"verifying"}`。

```json
{
  "status": "verifying",
  "verificationItems": [{
    "name": "驱动端振动",
    "result": "已复测",
    "measuredValue": 3.2,
    "unit": "mm/s",
    "attachmentRefs": ["ATT-AC07-01"]
  }]
}
```

3. 主管发送 `{"status":"processing","returnReason":"补充第二次复测记录"}`。工单回到处理中，原结果仍可查看。

```json
{
  "status": "处理中",
  "returnReason": "补充第二次复测记录",
  "closedAt": null,
  "verificationItems": [{"name":"驱动端振动","result":"已复测","measuredValue":3.2,"unit":"mm/s","attachmentRefs":["ATT-AC07-01"]}]
}
```

4. 技师补充结果并再次提交。

```json
{
  "status": "verifying",
  "verificationItems": [{
    "name": "驱动端振动",
    "result": "第二次复测已记录",
    "measuredValue": 3.1,
    "unit": "mm/s",
    "attachmentRefs": ["ATT-AC07-01", "ATT-AC07-02"]
  }]
}
```

| 核验项字段 | 校验规则 |
| --- | --- |
| `name` | 必填，去除首尾空白后 1 至 255 字符，同一工单内唯一 |
| `result` | 1 至 500 字符。处理中可暂缺，提交验收时逐项必填 |
| `measuredValue`、`unit` | 同时填写或同时省略。数值为有限 JSON 数字，可为零。单位 1 至 32 字符 |
| `attachmentRefs` | 每项最多 8 个不重复标识。支持 UUID 或 `ATT-` 加 1 至 60 个字母、数字、下划线或短横线，后缀首位须为字母或数字 |

工单最多 50 个核验项。PATCH 省略数组会保留原值。传入数组时须发送完整非空列表，
不可删除或改名，未提交的可选字段不会自动保留。核验项不接收额外字段。
附件仅保存标识，B 不上传、下载或检查附件是否存在。请勿提交图片内容、文件路径、链接或凭据。
实际附件服务的授权、大小、格式与存储策略待前后端共同确认。

## 3. 验收、取消和归档

主管发送验收请求。实际措施必填，根因和设备状态可选，仅验收时可以填写。

```json
{"status":"completed","actionTaken":"复核零点并记录两次读数","rootCause":"测点偏差","deviceState":"运行正常"}
```

服务端写入维修履历，按需更新设备状态，将关联的草稿诊断转为已确认，并保留核验项与最近一次退回要求。
`GET /api/v1/maintenance-records?workOrderId=WO-20261214-01` 可查询 `actionTaken` 和 `rootCause`。

对另一张误建的待处理工单，可发送 `{"status":"cancelled","cancelReason":"同一问题重复建单"}`。
已取消工单保留取消原因，不生成验收履历。退回和取消原因均为 1 至 500 字符，不能只含空白。
已完成的工单不可取消、重开或改写结果。

主管单独发送 `{"archived":true}` 归档。重复归档返回原工单，不重复写审计。

```json
{
  "id":"WO-20261214-01",
  "status":"已完成",
  "closedAt":"2026-12-14T04:10:00+00:00",
  "archived":true,
  "archivedAt":"2026-12-14T04:12:00+00:00"
}
```

- `GET /api/v1/work-orders?archived=true&status=completed` 仅查已归档的已完成工单。
  `archived=false` 仅查未归档，省略时保留原列表范围。支持按 `q` 搜索编号和标题。
- 主管可在 `GET /api/v1/audit-events?entityType=work_order` 按 `action` 查询
  `work_order.submit`、`work_order.return`、`work_order.complete`、
  `work_order.cancel` 和 `work_order.archive` 等记录。前后快照包含工单编号和核验项。
- 旧工单默认核验项为空数组，仍可直接提交验收，主管退回时可省略退回原因。
  所有工单取消时都须注明原因，完成时都须填写实际措施。

## 错误处理

| HTTP | 错误码 | 例子 |
| --- | --- | --- |
| 401 | UNAUTHORIZED | 令牌缺失或失效 |
| 403 | FORBIDDEN | 技师更新他人工单或尝试主管操作 |
| 404 | NOT_FOUND | 工单不存在或属于其他组织 |
| 409 | INVALID_TRANSITION / INVALID_STATE / CONFLICT | 跳过验收、提前归档、变更终态或重复关联诊断 |
| 422 | VALIDATION_ERROR | 实测值缺单位、提交时缺结果、缺少取消原因、归档混传其他字段 |

核验项尚未填完时返回 422。前端应保留表单并提示补齐。

```json
{"error":{"code":"VALIDATION_ERROR","message":"请逐项填写核验结果后再提交验收","details":null}}
```
