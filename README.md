# 华海农业物联网平台 MVP

本项目依据 [`华海农业物联网系统总体设计方案-v1.0.md`](../总体设计文档/华海农业物联网系统总体设计方案-v1.0.md) 和 `智慧农业物联网通信协议规范（v2.1）` 实现，全部代码位于“华海农业物联网”目录内，未引用爱买买的代码、分支、数据库或秘密。

拟建管理后台的权限、CRUD、数据不可变、AI审核和投喂控制边界见
[`华海物联网管理后台设计方案-v1.0.md`](../总体设计文档/华海物联网管理后台设计方案-v1.0.md)。
阶段实现与验收边界见 [`docs/admin/PHASE_STATUS.md`](docs/admin/PHASE_STATUS.md)。当前已有本地
Phase 0迁移候选、Phase 1 IAM/只读API、Phase 2内存CRUD和可交互React前端，但尚未迁移或部署到ECS。

逐项完成度与不能越界的结论见 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)。

按当前代码生成的可交互数据流图见 [`architecture/华海农业物联网代码数据链路.html`](architecture/华海农业物联网代码数据链路.html)，与旧图的逐项差异及面向用户的系统说明见 [`architecture/代码链路对比与系统流程说明.md`](architecture/代码链路对比与系统流程说明.md)。

## 已实现的数据路径

```text
PC测试生成器 / 后续认证网关
        │  v2.1 UTF-8 JSONL
        ▼
接入校验 ──坏包摘要──► PostgreSQL ingest_rejections
        │
        ▼ 先持久化
PostgreSQL ingest_messages (inbox)
        │ claim / lease / retry / dead-letter
        ▼
worker ──数值遥测──► TDengine telemetry_numeric ──REST查询──► 大屏API
   │
   └──事件/低频事实──► PostgreSQL observation_events
```

关键保证：

- 只接受冻结注册表中的五位 `4xxxx` 上行 code；三位旧编码与未知生产 code 明确拒绝。
- PC 数据只能进入 `/api/iot/v1/ingest/test` 或测试 TCP，来源由服务端固定为 `TEST_GENERATOR`，调用方不能自称 `DEVICE`。
- PostgreSQL inbox 成功只表示 `QUEUED`；必须等 worker 成功后，数值才会在 TDengine/大屏查询中可见。
- TDengine 不可用时保留 inbox 并指数退避；超过次数进入 `DEAD`，不假装写入成功。
- `40105` 等 PostgreSQL 事件和 TD+PG 双目标指标均有独立、幂等的事件写入。
- inbox 显式保存标准化 `quality/time_source`；人工 `BACKFILL` 不会在 worker 后静默变成 `GOOD/DEVICE_RTC`。
- 原始数据不会被 AI 覆盖；最新值 API 附带基于协议采样周期计算的 `FRESH/DELAYED/STALE` 状态。

## 本交付包含

- v2.1 JSONL 严格解析、TCP 拆行、48 项冻结指标注册表；
- 来源、质量、时间来源、原值、传感器标定版本和物理合理性标记；
- PostgreSQL 可靠 inbox、拒绝审计、租约、重试和死信；
- TDengine REST 写入、latest/series/站点/点数查询；
- PostgreSQL 站点地图信息、批次与病毒病菌/DNA/无抗/药残检测摘要查询；
- 原始遥测 REST、WebSocket 增量与断流 `stream.gap` 恢复提示；
- 基于资料阈值的水质硬闸门、证据快照和人工审核建议模型；
- 鱼群数量/体重/水质等证据驱动的投喂计划与最小 `30212 duration_sec` 包；
- PostgreSQL 20 张领域表、演示元数据、TDengine 超级表、固定容器版本与备份脚本；
- 大屏只读适配器 [`dashboard/huahai-dashboard-client.js`](dashboard/huahai-dashboard-client.js)，刷新周期直接读取指标注册表，不生成替代数值。

## 两种运行方式

### 1. 零基础设施内存演示

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
mkdir -p runtime
python -c 'from pathlib import Path; p=Path("runtime/test_ingest_token"); p.write_text("Ti1!"+"0"*48); p.chmod(0o600)'
export HUAI_ALLOW_TEST_SOURCE=true
export HUAI_TEST_INGEST_TOKEN_FILE="$PWD/runtime/test_ingest_token"
huahai-iot serve
```

另一个终端执行：

```bash
source .venv/bin/activate
huahai-iot seed-demo --base-url http://127.0.0.1:8080 \
  --token-file "$PWD/runtime/test_ingest_token"
curl http://127.0.0.1:8080/api/iot/v1/stations/aquaculture_station_01/latest
```

此方式重启即清空，仅用于接口/规则演示。

### 2. PostgreSQL + TDengine 单 ECS 演示链路

严格按 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) 创建数据盘目录和四个文件秘密，然后：

```bash
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
docker compose --env-file deploy/.env -f deploy/docker-compose.yml up -d

source .venv/bin/activate
set -a
source deploy/.env
set +a
huahai-iot serve
```

`huahai-iot serve` 在数据库模式下会启动 API、明确标记为测试来源的 TCP 接入和 inbox worker。`GET /readyz` 同时检查 PostgreSQL、TDengine和 worker 状态。

## 管理后台本地全栈演示

管理后台的隔离API演示必须显式确认，并且只绑定 `127.0.0.1:8081` 和 `127.0.0.1:4174`：

```bash
export HUAI_ADMIN_DEMO_CONFIRM=HUAI_ADMIN_DEMO_LOCAL_ONLY
scripts/run_admin_demo.sh
```

浏览器打开 `http://127.0.0.1:4174/`。最小只读账号为 `viewer`，本地演示密码为
`demo-only-local`。所有夹具保持 `TEST_GENERATOR`，不代表现场传感器事实；脚本会优先使用项目
`.venv/bin/python`，API健康检查失败时不会启动前端。该入口没有设备下发、执行回执或远程急停路由。

API模式与纯前端演示使用不同构建目录：`admin-web/dist/api` 和 `admin-web/dist/demo`。未显式指定模式
的构建会失败，API工件不包含前端演示账号和验证码。

## 大屏接口

| 接口 | 用途 |
|---|---|
| `GET /api/iot/v1/metrics` | 指标名称、单位、采样周期和宽物理量程 |
| `GET /api/iot/v1/dashboard/overview` | 站点数、存储模式、遥测点数 |
| `GET /api/iot/v1/stations` | 中国地图站点、经纬度、基地/批次信息 |
| `GET /api/iot/v1/stations/{id}/latest` | 最新原始值、来源、质量、新鲜度 |
| `GET /api/iot/v1/stations/{id}/series` | 时间窗、code过滤和保证稀疏指标不被饿死的按指标降采样 |
| `GET /api/iot/v1/stations/{id}/inspections` | 检测摘要，不泄露私有 OSS key |
| `GET /api/iot/v1/stations/{id}/decision-advice` | 只返回 `APPROVED` 且未过期建议 |
| `WS /api/iot/v1/dashboard/stream` | 增量事件；溢出时要求重新拉取快照 |

浏览器只访问 HTTPS API/WSS，不直连 TCP 网关、PostgreSQL 或 TDengine。现有线上 `/screen/` 尚未自动切换到本 API；把适配器接入、配置 Nginx 同源代理并完成浏览器验收后，才能称为大屏已接线。

## 协议展示周期测试生成器

ECS 演示环境可显式开启服务端生成器：

```bash
HUAI_DEMO_GENERATOR_ENABLED=true
HUAI_DEMO_GENERATOR_PROFILE=aquaculture
HUAI_DEMO_GENERATOR_TICK_SECONDS=5
```

它只覆盖当前已有 ACTIVE 网关、传感器、有效标定和活动批次的武汉水产站点。20项数据按
《展示数据说明 20260123》的 `display_interval_seconds` 产生；该周期用于大屏/数据链路联调，
不替代专项文档中仍有冲突的生产推荐采样周期。所有事实保持 `TEST_GENERATOR` 和
`SERVER_RECEIVE` 标记，生产环境会拒绝该配置。生成器不直接写库，而是走协议解析、
PostgreSQL inbox、worker、TDengine/PostgreSQL 事件的既有路径。

部署更新使用 `scripts/deploy_demo_generator_update.sh`，必须提供明确确认值和更新包 SHA-256；
脚本会先保存既有源文件与 `.env`，失败时恢复旧文件、精确删除新增文件并重启旧服务。

## AI建议与投喂安全边界

- 建议默认 `PENDING_REVIEW`；公众接口与 WebSocket 不返回未审核、拒绝或过期建议。
- 内存演示的审核/投喂接口默认关闭；只有配置文件密钥并显式开启后才可调用，审核人来自认证主体而非请求体。
- 测试来源、非 `GOOD`、过期或缺失证据不能生成自动投喂计划。
- 同一计划只能生成一个命令；数据库也有 `feeding_commands.plan_id UNIQUE` 防线。
- 标定超过 30 天、命令超过 3600 秒、水质复核失败、日目标超限或计划过期均拒绝。
- 人工接口不能写入 `DISPATCHED/EXECUTING/SUCCEEDED/FAILED`；命令构造只返回 `PENDING_NOT_DISPATCHED`，没有发送器/回执就不能形成执行事实。
- 投喂草案、待审核状态和命令元数据不进入公众 WebSocket；只发布已批准摘要及其撤回。
- 数据库模式暂不开放建议/投喂写接口，因为完整的 PostgreSQL 事务适配尚未接线；系统返回 503 而不是退回内存。
- v2.1 尚无命令 ID、防重放、停止命令和设备回执，因此当前 `30212` 只能称为“审批后的受控包构造”，不得连接真实投饵机。

## 真实设备尚需完成

本交付没有宣称生产完成。接真实 ED1 前仍需：TLS/VPN、每台网关凭证、凭证到 `node_id` 绑定、在入 inbox 时固化站点/网关/传感器绑定版本、真实传感器量程与标定验收、v2.2 控制回执与急停、OSS 私有证据链、RDS/专用 ECS 迁移决策、压力测试、恢复演练、线上大屏接线和真实设备验收。

## 质量检查

```bash
source .venv/bin/activate
ruff check .
pytest -q
python -m compileall -q src
python -m pip check
scripts/smoke_database_e2e.sh
```

数据库容器、首次建表、运行账号、真实 inbox→worker→TDengine→查询链路及 PostgreSQL 事件/拒绝审计均应按部署手册重新在目标 ECS 验证；本机通过不等于阿里云已部署。

## 水产预警持久化候选（2026-09-07）

设计见 `docs/AI水产预警系统设计-v1.md` v1.2第17节；实现、审查与测试见 `docs/AQUACULTURE_IMPLEMENTATION_20260907.md`。新增021为独立演示领域，后台可改规则/场景和确认，大屏共享只读投影；物理设备与正式生产规则未验收。发布须以记录中的精确候选和现场SHA为准。

## 农户公司参考公式（本地候选）

`farm/019_reference_formulas.sql` 为公式结果建立按修订不可变的独立快照，包含模板／公式版本、原输入与来源、计算值、人工校正值和原因。公司默认没有公式；设置沿用模板新版本，修改有效公式配置同时需要 `templates.publish` 与 `formulas.configure`。`POST templates/{id}/validate` 检查定义与样例；`POST templates/{id}/calculate` 为授权单元／塘期提供只读参考。

解释器只接受有界数值、四则运算、条件比较及 `min/max/abs/round` 白名单，不使用 `eval`，不支持公式级联或外部调用，也不自动换算不同单位。逐来源日龄依据每次有效放养／补苗的冻结基地业务日期，首日第1天；转塘按当时已存在的来源集合传播，不推算各来源当前数量，不自动合计推荐。原始来源数量另验来源记录权限，历史／回执读取也重验，失去权限后遮盖相关输入和依赖结果。

参考与人工校正不改变库存、实际投喂、数量账、设备执行或预留额度。补附件原样复制旧计算快照，不以今天或新模板重新计算。真实微信、真机离线／视觉以及推理提供方验收仍独立进行；本地测试不代表发布。
