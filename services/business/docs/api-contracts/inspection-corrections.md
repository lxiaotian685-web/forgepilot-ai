# B1 巡检、修正与趋势

接口均使用 Bearer 会话。设备编号取自当前组织的设备档案，测点 ID 取自保存响应或列表。以下为虚构样例，响应只列关键字段。

## 批量巡检

技师及以上调用现有 `POST /api/v1/devices/AC-07/parameters/batch`。一批使用同一个带时区的采集时间。已保存的同设备、同指标、同一时刻重复提交返回 409，整批不写入，也不重放旧结果。请求内指标重复或单位错误返回 422。出现超时可按采集时间查记录，保留原表单等待核对。详见[完整单位表和批量接口](../batch-inspection.md)。

```json
{
  "recordedAt": "2026-12-14T08:00:00+08:00",
  "sourceRef": "R9-AC07",
  "items": [
    {"name": "temperature", "value": 81, "unit": "°C"},
    {"name": "vibration", "value": 3.5, "unit": "mm/s"},
    {"name": "pressure", "value": 0.7, "unit": "MPa"}
  ]
}
```

成功返回 201 和同一批次的 3 个测点。首项如下。

```json
{"id":"4947caf2-fefe-4d40-b14e-adcb9971196a","deviceId":"AC-07","name":"temperature","value":81,"unit":"°C","source":"manual","sourceRef":"R9-AC07","isAuthoritative":true,"recordedAt":"2026-12-14T00:00:00+00:00"}
```

## 误录修正

技师及以上调用 `POST /api/v1/devices/AC-07/parameters/4947caf2-fefe-4d40-b14e-adcb9971196a/corrections`。请求仅接受有限数值和 1 至 500 字符的非空理由。沿用原单位、测点编号、来源和采集时刻。数值整数最多 12 位，小数最多 6 位。

```json
{"value":78,"reason":"核对读数"}
```

成功返回 200。前端用 `correctionCount` 标记已修正，保留 `source` 的原始采集渠道。

```json
{
  "id":"4947caf2-fefe-4d40-b14e-adcb9971196a",
  "name":"temperature","unit":"°C","source":"manual",
  "value":78,"originalValue":81,"correctionCount":1,
  "correctionReason":"核对读数","correctedAt":"2026-12-14T00:01:00+00:00",
  "correctedBy":"00000000-0000-4000-8000-000000000102"
}
```

主管及以上对同一路径发起 GET，可用 `page` 和 `pageSize` 分页查看改值前后快照。旧 PATCH 仍可使用。旧接口改值也会计入历史，单改备注等元数据不计入修正次数。旧记录无原因时返回 null。原始值取最早一次可追溯改值的前值。

```json
{"items":[{"action":"device_parameter.correct","reason":"核对读数","before":{"value":81},"after":{"value":78}}],"page":1,"pageSize":20,"total":1,"totalPages":1}
```

## 读取规则

当前组织有效成员可调用 `GET /api/v1/devices/AC-07/parameters?name=temperature` 查看趋势。按采集时间倒序，时间相同按名称排序。改值不会新增趋势点。使用 `from` 和 `to` 按采集时间筛选，带时区时先转换为 UTC，包含两个端点。

- 默认只显示未软删除、权威且来源非模型推断的读数。`includeNonAuthoritative=true` 可查看非权威历史，`source=model_inference` 可单查推断。
- 追加 `latest=true` 后，先应用筛选，再对每个名称选出最新有效值，最后分页。此时不会纳入非权威读数。修正旧测点不会使它越过更晚的采样。
- 401 表示未登录或令牌失效，403 表示角色不足，404 表示设备或测点不可见，含跨组织、设备不匹配或已删除。重复值和非权威测点的专用修正请求返回 409，字段校验失败返回 422。审计失败时修正和审计一起回滚。

```json
{"error":{"code":"CONFLICT","message":"修正值与当前值相同","details":null}}
```
