# 国赛业务后端联调说明

林同学负责 B1 至 B4。任务分支为 `task/b-r9-national-business`，开发基线为 `7640b75`。本轮沿用现有业务服务、角色和组织边界，未增加运行依赖或环境变量。

## 接口交接

本地联调使用 `http://127.0.0.1:8001/api/v1`。用 `AUTH_MODE=token` 和独立随机的 `AUTH_SECRET` 启动业务服务，通过 `POST /auth/login` 登录。后续请求携带 `Authorization: Bearer <令牌>`。组织和操作者由服务端识别。请求字段、权限、错误和响应示例见[完整 OpenAPI](api-contracts/business-api.yaml)及下表。

| 任务 | 对接方 | 调用规则 |
| --- | --- | --- |
| [B1 巡检与修正](api-contracts/inspection-corrections.md) | A | 沿用批量接口。201 后刷新趋势和最新值。重复巡检返回 409，保留表单并核对已有记录。修正以测点 UUID 定位，保留采集时刻和原值。 |
| [B2 工单核验](api-contracts/work-order-verification.md) | A | 创建工单或诊断派单时提供核验项。技师回填本人任务，主管退回、验收、取消和归档。归档是独立标志，已完成和已取消两种终态仍可查询。 |
| [B3 诊断版本](api-contracts/diagnosis-versions.md) | A、C | C 生成分析，B 保存历史。用诊断业务编号和当前版本追加一轮。收到版本冲突时保留输入并重新读取。派单建议带上页面显示的版本，派出后冻结。 |
| [B4 持久化](persistence.md) | A、集成负责人 | 在隔离副本验证升级，受管库迁移到 `0005_verification_history`。SQLite 演示库自动补列。数据库和文件备份范围见恢复文档。 |

## 兼容性与待确认事项

- 保留原批量巡检的事务和唯一约束。重复请求不会重放第一次的成功响应。趋势默认排除模型推断和非权威读数，原始数据查询见 B1。
- 旧工单没有结构化核验项时仍可按原流程处理。带核验项的工单提交验收前必须填完结果，退回时需填写补充要求。主管验收仍须填写实际处理措施。
- 旧诊断可直接查询第 1 版。原有 `evidence` 可按旧格式保存。B 不生成模型分析，也不把用户回答自动标为设备实测值。
- 附件仅接受引用标识，不接收文件内容。上传鉴权、大小、格式和对象存储尚待 A、B 确认。前端与知识服务的实现分别由 A 和 C 负责。
- 422 错误保留字段位置、类型和原因，省略原始输入。工单退回、提交、验收、取消及归档分别写入审计事件，客户端如按动作筛选需更新选项。

## 本地复现

在 `services/business` 已安装开发依赖的虚拟环境运行。测试只使用独立数据库。原测试夹具会清空配置的非 SQLite 测试数据库，不能把业务库地址传入 `TEST_DATABASE_URL`。

```powershell
$env:APP_ENV = "development"
$env:AUTH_MODE = "demo"
$env:TEST_DATABASE_URL = "sqlite+pysqlite:///:memory:"
$env:DATABASE_URL = "sqlite+pysqlite:///:memory:"
python -m pytest -q
python -m ruff check .
```

[跨模块验收测试](../tests/test_r9_persistence.py)在临时文件库内开启 Bearer 登录。以 AC-07 为例，一次写入温度、振动和压力，将温度从 81 °C 修正到 78 °C 后检查趋势。保存两轮诊断，按第 2 版派单。技师回填实测值，主管退回要求补充记录。技师补交附件标识并再次提交，主管验收和归档。重新初始化服务并从备份恢复后，分别核对测点、两个版本、两次送审、附件标识和唯一维修履历。

## 2026 年 12 月 14 日本地实测

Windows 下使用业务服务虚拟环境，业务测试共 165 项，较基线增加 42 项。本次命令及末行输出如下。

```text
> .\.venv\Scripts\python.exe -m pytest -q
165 passed, 1 warning in 22.08s
> .\.venv\Scripts\python.exe -m ruff check .
All checks passed!
```

警告来自 Starlette 的 TestClient 对 httpx 的弃用提示。本轮未改测试客户端依赖。

| 验收范围 | 观察结果 |
| --- | --- |
| 请求与权限 | 令牌缺失、越权、跨组织访问分别按接口预期拦截。并发提交同一巡检批次得到 201 和 409，只写入一组测点与审计 |
| 故障回滚 | 模拟批次、修正、诊断追加和工单验收的审计写入失败，验证未留下部分业务记录 |
| 多轮与历史 | 同一父版的两个追加请求只有一个成功。追加与按旧版派单并发时也只有一个成功。派单后版本冻结，验收后维修履历只写一次 |
| 持久化 | 备份包含 WAL 中已提交的记录，未提交记录不进入副本。恢复目标已存在时拒绝覆盖。重启和恢复后，退回、重提、归档及附件引用可查 |
| 接口文档 | 解析 YAML 并检查重复键与内部引用。9 个写接口的顶层请求字段与 FastAPI 一致，三份说明中的 22 段 JSON 均可解析 |

另用基线 `7640b75` 的业务源码生成独立旧演示库。连续执行两次新版初始化，新增 4 个工单字段。使用旧库副本验证 `0004 → 0005 → 0004` 后，工单 ID、编号、状态、创建时间和下列记录数均与原库一致，SQLite 完整性检查为 `ok`。

```text
organizations=2  devices=7  device_parameters=31  diagnoses=2
work_orders=6  maintenance_records=1  audit_logs=3
```

上述结果来自 B 服务本地 API 和 SQLite。PostgreSQL 仅编译了本轮升级与回退 SQL，未连接实例。未执行浏览器、C 服务模型或公网联调。
