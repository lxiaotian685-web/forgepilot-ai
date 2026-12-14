# B4 业务数据的升级、备份与恢复

下列命令在 `services/business` 下运行。使用独立的本地演示库或隔离测试库。生产库的备份和发布由集成负责人安排。

## 存储位置

| 数据 | 位置 | 备份范围 |
| --- | --- | --- |
| 业务数据库 | 连接由 `DATABASE_URL` 决定。仓库启动脚本使用 `services/business/forgepilot-demo.db`，直接启动业务服务且未配置时使用工作目录的 `forgepilot.db` | 备份整库，包含账号、设备、测点、审计、诊断、版本、工单、维修履历 |
| 测点修正 | `device_parameters` 保存当前值，`audit_logs` 保存原值、历次变更及操作人 | 两表必须恢复到同一时点 |
| 核验附件 | `work_orders.verification_items[].attachmentRefs` 仅存标识，核验变更也会留在审计中 | 恢复数据库只能还原引用。当前 B 无上传目录、附件二进制或下载接口 |
| 诊断 | `diagnoses` 保存最新状态，`diagnosis_versions` 存各轮快照 | C 的原文、知识库及未来的文件存储需另行备份 |

附件引用不会触发网络请求。A、B 确认上传鉴权、所属组织、类型、大小和对象存储位置后再接文件服务。不要传入图片正文、访问令牌或含签名的链接。备份可能包含业务与账号信息，应放在受控目录并限制访问，禁止加入 Git。容器本地 SQLite 文件随实例替换可能丢失，长期环境应使用持久化数据库。

## 本地 SQLite 演示库

原有演示库由 `app.seed` 直接建表，通常没有 Alembic 版本表。下例先备份旧库，再恢复到一个**全新文件**上演练升级。原文件和备份都不被覆盖。脚本使用 SQLite 在线备份 API，并校验副本的 `PRAGMA integrity_check`。源文件不存在、缺失工单表或目标已存在均会停止。

```powershell
$python = ".\.venv\Scripts\python.exe"
$folder = Join-Path $env:LOCALAPPDATA "ForgePilot\backups"
New-Item -ItemType Directory -Path $folder -Force | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backup = Join-Path $folder "business-$stamp.db"
$restored = Join-Path $folder "restore-$stamp.db"
& $python scripts/sqlite_copy.py .\forgepilot-demo.db $backup
if ($LASTEXITCODE) { throw "备份失败" }
& $python scripts/sqlite_copy.py $backup $restored
if ($LASTEXITCODE) { throw "恢复失败" }
$previous = $env:DATABASE_URL
try {
    $env:DATABASE_URL = "sqlite+pysqlite:///" + $restored.Replace('\', '/')
    & $python -m app.seed
    if ($LASTEXITCODE) { throw "演示库升级失败" }
    & $python -m app.seed
    if ($LASTEXITCODE) { throw "演示库重启检查失败" }
} finally {
    $env:DATABASE_URL = $previous
}
```

已有演示组织时，重复运行会保留用户数据。初始化会补齐缺少的工单列和诊断版本表。对还没有演示组织的文件，`app.seed` 会写入虚构样本，因此仅用于演示。新版启动脚本会对它指定的演示文件执行此初始化。若需回到旧版，请停写后从**升级前备份**再恢复到一个新文件，用匹配的旧代码和显式 `DATABASE_URL` 验证后再切换。仓库根目录的演示脚本会覆盖该环境变量，检查恢复副本时请在业务服务目录直接启动服务。

## Alembic 管理的数据库

升级前暂停写入、备份并记录当前 revision。PostgreSQL 环境需安装已有的 `postgres` 依赖组。使用既有的受控配置注入 `DATABASE_URL`，不把密码写入示例、日志或命令历史。以下 PostgreSQL 客户端命令使用已配置的连接服务别名，示例中的 `forgepilot_restore` 指向**单独新建的空库**。执行前核实目标、源库和备份文件名。

```powershell
$backupFile = Join-Path $env:LOCALAPPDATA ("ForgePilot\backups\business-" + [guid]::NewGuid() + ".dump")
New-Item -ItemType Directory -Path (Split-Path -Parent $backupFile) -Force | Out-Null
pg_dump --dbname="service=forgepilot_source" --format=custom --file=$backupFile
if ($LASTEXITCODE) { throw "备份失败" }
pg_restore --exit-on-error --single-transaction --no-owner --dbname="service=forgepilot_restore" $backupFile
if ($LASTEXITCODE) { throw "隔离恢复失败" }
```

在 `DATABASE_URL` 已指向隔离恢复库的环境中核对并演练迁移。

```powershell
python -m alembic current
python -m alembic upgrade 0005_verification_history
python -m alembic current
```

旧版本 `0004_work_order_planned_start` 升级后，存量工单默认核验项为空，归档时间、退回原因和取消原因均为空。历史诊断按第 1 版读取，首次追加时在同一事务补存原版。没有用推测值回填历史原因。上游早期 Alembic 脚本使用 PostgreSQL 特有类型，空白 SQLite 演示库使用上一节的建库方式。

**回退会丢弃新增列和整张版本表。** 先另存升级后全库并暂停写入。只在隔离副本上执行 `python -m alembic downgrade 0004_work_order_planned_start` 验证结构回退。需要按原时间点完整恢复时，从升级前备份恢复到空库，检查后切换到旧服务和对应数据库。仅降级结构不会恢复旧的业务状态，新写入数据需要单独核对。

## 恢复验收

1. 在新库检查迁移版本、组织数量、工单编号和状态、维修历史条数。确认服务 `/ready` 可用后，再用同一组织的账号检查业务记录。
2. 对照修正前后值、诊断第 1 与第 2 版、附件引用、退回原因和验收记录。确认已归档工单仍可查，其他组织看不到该记录。
3. 用 `python -m pytest -q tests/test_r9_persistence.py` 重现隔离实验。测试用临时 SQLite 文件，分别验证升级和回退、原有无版本表的演示库、PostgreSQL 离线 DDL、重启及备份恢复。PostgreSQL 离线编译不能证明在线迁移已成功。
