# Flow Desk 部署方案

**IAM 注册与临时 HTTPS IP 入口：** Gateway 的 IAM provider issuer/client ID 生成 `setup-status.iam_registration_url`；生产 `auth.local.allow_registration: false`。宿主配置 `nginx/flowdesk-public-ip-8080.conf` 将 `:8080` 切为 TLS，复用 IAM IP 证书，并保留原始 Host 端口与 `X-Forwarded-Proto=https` 供同源校验。入口为 `https://175.178.62.55:8080/login`；自签证书需客户端显式信任。修改宿主配置时先备份，`nginx -t` 后 reload，失败恢复备份。公网真实密码验证只能在受信任的 HTTPS 连接上进行。

## 腾讯云自动部署

仓库的 [Deploy Flow Desk to Tencent Cloud](../../.github/workflows/flowdesk-tencent-deploy.yml) 在 `main` 推送或手动触发时运行。它等待同一 commit 的 Lint、前后端单测和已触发的 Backend Blocking IO、Replay E2E、Skill Quality Review 成功，再检查产品扩展快照与发布脚本，构建带 commit 标签的 Gateway/Frontend 镜像并推送到 GHCR。完整 `E2E Tests` 是独立的浏览器回归报告，当前不作为发布门禁；失败仍需单独修复。发布请求只包含 commit、两个镜像 digest、公开 Skill 和 Nginx 配置；服务器的 `.env`、`config.yaml`、`extensions_config.json`、数据库和运行目录不由 GitHub 仓库覆盖。

服务器 `/usr/local/lib/flowdesk/receive_release.py` 是 root 拥有的受限入口，`authorized_keys` 为 CI 独立公钥指定强制命令。GitHub Actions Secrets 为 `FLOWDESK_DEPLOY_SSH_KEY` 和 `FLOWDESK_DEPLOY_KNOWN_HOSTS`；前者只供此流程使用，后者固定服务器的 ED25519 主机密钥。CI 用短期 `GITHUB_TOKEN` 登录 GHCR，服务器使用临时 Docker 配置拉取镜像，凭据不会保存在服务器。两个镜像必须声明相同的 `org.opencontainers.image.revision`。部署前会检查剩余磁盘空间，并在停止入口、前端和 Gateway 后制作 PostgreSQL dump 与 `/data/flowdesk` 文件快照。升级后检查 Gateway、数据库、checkpoint、登录页和产品 API；失败时尝试恢复旧镜像、数据库和文件。恢复快照在 `/srv/flowdesk-backups`，需要另外复制到异机并做恢复演练；自动部署的备份与回退不能代替正式的异机备份。

接收端先拉取两张新镜像，再要求磁盘至少剩余 6 GiB 才开始停服务和备份。若发布在此处拒绝，先用 `df -h /` 和 `docker system df` 核对空间，再按镜像 revision 与容器引用逐一清理不再使用的旧 Flow Desk 镜像；保留当前运行镜像和待发布镜像，以便回退和重试。不要对生产主机执行无差别的卷或镜像清理。

这条流程严格执行上述 CI 门禁，未通过前不会更新服务器。后续推送 `main` 时，只有门禁检查全通过才自动更新。发布状态看 GitHub Actions 和服务器 `/srv/flowdesk/deployed-revision`；不要手工修改受限部署脚本的生产副本而不更新仓库源码。

默认 DeerFlow 服务栈主要面向开发。此部署方案增加自有 PostgreSQL 16 服务，并让 Gateway 将应用数据、LangGraph checkpoint、运行事件和 Custom Agent 定义持久化到该数据库。

## 配置与启动

1. 检出已经在测试环境验证过的产品版本，并安装 Docker Engine 与 Compose 插件。生产主机不需要本地 Node.js、Python 或 `make install` 开发依赖。
2. 若运行配置不存在，依据仓库模板创建根目录 `.env`、`config.yaml`、`extensions_config.json` 和 `frontend/.env`。将 `config.postgres.fragment.yaml` 合并到被 Git 忽略的根目录 `config.yaml`，并保留当前 checkout 的 `config.example.yaml` 中的 `config_version`。
3. 在根目录 `.env` 中填入 `DEER_FLOW_CONFIG_PATH`、`DEER_FLOW_EXTENSIONS_CONFIG_PATH` 和 `DEER_FLOW_HOME` 的绝对路径，并设置 `BIND_HOST=127.0.0.1`、`UV_EXTRAS=postgres`、`POSTGRES_PASSWORD`、`BETTER_AUTH_SECRET`、`DEER_FLOW_INTERNAL_AUTH_TOKEN`。为每个密钥生成不同的 URL-safe 随机值。不要提交 `.env`、`config.yaml` 或真实用户数据。
4. 使用 PostgreSQL 覆盖配置启动所需服务。显式指定服务名可以避免单机部署启动可选 Kubernetes Provisioner：

   ```powershell
   docker compose --env-file .env --project-name deer-flow -f docker/docker-compose.yaml -f product/deploy/docker-compose.postgres.yaml up --build -d postgres redis frontend gateway nginx
   ```

5. 检查 Gateway readiness 接口，创建首个管理员并测试一条会话；重启服务后确认账号和历史仍然存在。对公网开放前，关闭开放注册。

本机 `make dev`（Gateway 在宿主机 8001，不是整套 Docker 栈）需要把 Postgres 端口打到 loopback。使用 `docker-compose.postgres-local.yaml`，不要绑 `0.0.0.0`。覆盖文件默认发布 `127.0.0.1:5433`，避开本机其他已占用 5432 的 Postgres：

```powershell
docker compose --env-file .env --project-name deer-flow `
  -f product/deploy/docker-compose.postgres-local.yaml up -d
```

根目录 `.env` 设置 `UV_EXTRAS=postgres`、`POSTGRES_PASSWORD` 以及 `DATABASE_URL=postgresql://deerflow:<密码>@127.0.0.1:5433/deerflow`，再把 `config.postgres.fragment.yaml` 合并进 `config.yaml`。

Windows 本机直接跑 uvicorn 且**没有** `--reload` 时，uvicorn 0.36 会使用 `ProactorEventLoop`，psycopg 无法连库，启动报 `psycopg_pool.PoolTimeout: couldn't get a connection after 30.00 sec`——这不是数据库故障。`make dev` 自带 `--reload`，会改用 Selector；单独起 Gateway 时需加上 `--loop app.gateway.event_loop:selector_event_loop_factory`（`backend/Makefile`、`scripts/serve.sh` 与 `docs/快速启动.md` 中的启动命令均已内置该标志，回归测试见 `backend/tests/test_gateway_event_loop.py`）。

## 首次构建前准备 Flow Desk 扩展

仓库内的 `product/backend-extension/` 是 Flow Desk 的自有 Gateway API。它提供产品 bootstrap、偏好、审计、文件目录和受限数据任务；Docker 镜像不会因为目录存在就自动加载它，因为 Python 扩展拥有 Gateway 进程权限。若需要完整的 Flow Desk 页面与 API，必须在受控构建环境把扩展作为可信插件安装，再构建并发布镜像。

在已经安装仓库构建依赖的受控 checkout 中执行：

```powershell
$extensionSource = (Resolve-Path .\product\backend-extension).Path
make extension-install "SOURCE=$extensionSource"
make extension-list
```

安装器会生成部署快照、更新锁定依赖并写入本地 `config.yaml`。提交/制作发布包时，确认镜像构建上下文包含 `backend/extensions/sources/` 与更新后的后端锁文件；不要把构建机的整个 `config.yaml` 或 `.env` 复制到服务器。服务器运行配置只合并该插件记录，保留安装器生成的 `package` 字段，并至少具有以下关键项：

```yaml
plugins:
  - name: flow-desk-product
    use: flow_desk_product_extension:install
    enabled: true
    required: true
    table_prefix: flowdesk_
    config:
      features:
        administration: true
      data_jobs:
        enabled: true
```

`required: true` 让插件加载、贡献路由挂载或产品存储服务启动失败时阻止 Gateway 启动，避免把缺少产品 API 的实例当作完整的 Flow Desk 服务交付；`administration` 只控制管理员页面是否显示，服务端仍校验真实管理员 principal。`data_jobs.enabled` 显式打开偏好删除与各类标记为 `partial` 的单范围导出；完整账号擦除仍未实现。若暂时不需要后台数据任务，可保持其关闭并隐藏对应入口。扩展源码、依赖锁、插件配置必须来自同一个经过验证的产品版本。

腾讯云轻量应用服务器的容量、端口、TLS、备份和升级方案见[服务器部署方案](../../docs/plans/服务器部署方案.md)。

PostgreSQL 数据保存在 Docker 卷 `product-postgres-data`。上传文件、Agent 工作区、记忆和短期 Flow Desk 导出文件位于 `DEER_FLOW_HOME`，应按保留策略纳入备份；只备份 SQL 并不完整。产品数据任务默认关闭；启用后，用户可以提交本人偏好、会话历史、项目空间、计划任务定义、自建 Agent 和记忆的删除任务，也可以分别导出偏好、会话、项目、计划任务、Agent、记忆和文件七类范围，或生成合并这些范围的 `account` ZIP。组合包在根目录含 `manifest.json`，外层始终标记为 `partial`，不是账号完整快照，也不会导出可恢复 checkpoint、部署密钥或其他用户数据。所有导出只读取 Gateway 暴露的 owner-scoped 数据，并采用有界分页；文件任务包括符合限制的线程上传/输出、工作区文件和项目资料架原件，工作区敏感名称路径、生成目录、符号链接/联接点会排除，正文不扫描密钥。文件中心的单文件删除和资料回收站操作不等于账号级文件清理，账号全量擦除仍未实现。每位用户最多一个活动任务、每小时最多创建十个新任务。此方案没有内置备份调度器，也不会自动迁移现有 SQLite 数据库。

## 已有 SQLite 环境迁移

仓库提供 `migrate_sqlite_to_postgres.py`，用于把**单个、统一的** `database.sqlite_path`（默认 `{database.sqlite_dir}/deerflow.db`）中的数据库行复制到已初始化的 PostgreSQL。该工具先做只读预检，只有带 `--apply` 且确认目标数据库名后才写入；来源以只读模式打开，并在复制期间保持一个一致的 SQLite 读取快照；core 与 `product` 目标 schema 的业务表都必须为空。目标表/列不匹配、必填列无法映射或外键形成循环时会拒绝迁移，不会把来源 Alembic 版本直接覆写到目标。应用数据和 checkpoint 中的常见表会一起检查；`alembic_version`、`flowdesk_alembic_version` 与 `checkpoint_migrations` 是版本账本，不作为业务行复制。每张表复制后会核对行数，失败会回滚整个目标事务。

此工具只搬运 SQL 数据行，不搬文件、工作区、记忆目录、配置或密钥；JSONL/内存型运行事件不在 SQLite 文件中，必须按各自存储另行处理。另行配置的 SQLite checkpointer 会被 CLI 拒绝，需独立评估。若使用文件式 Custom Agent/托管 Subagent，还需运行现有 `backend/scripts/migrate_agents_to_db.py`；这不是本工具自动完成的步骤。迁移仍须先在授权副本验证登录、会话历史、checkpoint 恢复、运行事件和产品扩展数据。

### 副本演练与正式迁移

1. 确认来源 checkout 与产品扩展版本，停止来源 Gateway/调度器和所有写入者；为 `deerflow.db`、`DEER_FLOW_HOME` 及关联外部存储制作同一维护窗口内的备份。不要直接在持续写入的数据库上执行复制。
2. 用受控产品镜像和 `required: true` 的 Flow Desk 扩展配置启动空 PostgreSQL 目标，让 Gateway 完成 core 与 `product` schema 迁移；不要创建目标管理员或导入任何业务数据。然后停止 Gateway。
3. 在包含对应后端依赖的 checkout 中，将当前运行配置指向该 PostgreSQL 目标，并以旧 SQLite 文件路径显式指定来源。先只运行预检：

   ```bash
   cd backend
   SOURCE_SQLITE=/secure/backup/deerflow.db
   uv run --locked --extra postgres python ../product/deploy/migrate_sqlite_to_postgres.py \
     --source-sqlite "$SOURCE_SQLITE"
   ```

4. 检查所有表名、行数及空目标预检结果。先在授权副本执行下面的应用命令：

   ```bash
   uv run --locked --extra postgres python ../product/deploy/migrate_sqlite_to_postgres.py \
     --source-sqlite "$SOURCE_SQLITE" \
     --apply --confirm-target deerflow
   ```

   将 `deerflow` 换成配置 URL 中的实际数据库名。在隔离栈验证用户登录、会话列表/历史、旧 checkpoint 可续跑、自有扩展设置和计划任务；对每个来源表抽样核对行数及关键 ID。
5. 正式迁移时再次停止全部写入者，使用最终一致来源快照重复预检，再执行同一命令并追加 `--apply --confirm-target <实际 PostgreSQL 数据库名>`。应用完成后保持来源备份只读，启动 Gateway，检查运行事件与文件/记忆存储，并在切流前保留回退窗口。

从 PostgreSQL 回退到旧 SQLite 会丢失切流后的新写入；回退时应恢复同一时间点的数据库与 `DEER_FLOW_HOME`，而不是只改连接配置。目标服务器尚未运行此迁移演练时，不得宣称历史数据迁移已验收。

## 备份起点

从运行中的容器使用 PostgreSQL 工具创建数据库 dump；通过组织的密钥管理系统保存相应时间点的 `DEER_FLOW_HOME` 快照和部署密钥。Gateway 写入暂停期间，让数据库备份和文件快照时间保持一致。在隔离服务栈中同时恢复数据库和文件，再将备份视为可用。

发布检查、Linux 服务器一致性备份命令和隔离恢复演练见[发布与恢复操作手册](OPERATIONS.md)。同机并行恢复须额外叠加 `docker-compose.isolated-recovery.yaml`，并使用不同 Compose project、`RECOVERY_STACK_NAME`、数据目录及 loopback 端口。仓库提供的是可执行演练流程，不代表已经在目标服务器完成恢复验收；SQLite 到 PostgreSQL 的历史迁移工具也必须先在授权副本单独演练。
