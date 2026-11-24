# 华海农业物联网演示数据底座部署手册

本文只覆盖总体设计 v1.0 的“演示单 ECS”数据底座：PostgreSQL 16 与 TDengine Community 同机运行。它不是高可用生产方案，也不表示真实 ED1、AI、自动投喂或信用确权链路已经验收。

## 1. 固定边界

| 项目 | 本版本决定 |
|---|---|
| 操作系统 | Ubuntu 22.04 LTS x86-64 |
| 容器编排 | Docker Compose v2 |
| PostgreSQL | `postgres:16.15-bookworm`，禁止浮动主版本或 `latest` |
| TDengine | 社区版 `tdengine/tsdb:3.4.1.6`，禁止 `latest` |
| PostgreSQL 数据 | `/data/postgresql` |
| TDengine 数据/日志 | `/data/tdengine/data`、`/data/tdengine/log` |
| 本机备份 | `/data/backups/postgresql`、`/data/backups/tdengine` |
| 网络 | Compose固定绑定 `127.0.0.1`；本演示配置禁止跨主机直连数据库 |
| 公网 | 不开放 5432、6030、6041；浏览器不直连数据库 |
| 密钥 | Docker secret 文件；不写入 `.env`、Git、命令参数或日志 |

PostgreSQL 保存站点、设备、指标注册表、可靠接入 inbox/outbox、AI 建议、投喂与审计；TDengine 只保存数值时序。未知生产 code 不得自动注册。

Compose 使用普通 bridge，因为本版本 Python 接入/API 进程运行在 ECS 主机上，需要通过已发布的回环端口访问容器；数据库端口在 Compose 中硬编码为 `127.0.0.1`，并由数据库认证形成第二道边界。不要把数据库网络改成公网通配绑定。

## 2. 文件说明

```text
deploy/docker-compose.yml          两个固定版本数据库与健康检查
deploy/.env.example                仅包含非秘密配置和秘密文件路径
sql/postgresql/001_schema.sql      PostgreSQL 核心表与最小权限组角色
sql/postgresql/002_demo_seed.sql   与现有PC生成器一致的演示站点/网关/传感器元数据
sql/postgresql/003_create_runtime_role.sh  从文件秘密创建最小权限运行账号
sql/tdengine/001_schema.sql        huahai_telemetry 与数值超级表
scripts/backup_postgresql.sh       pg_dump 自检、校验和、保留策略
scripts/backup_tdengine.sh         taosdump、自检、校验和、保留策略
scripts/provision_ecs_databases.sh 阿里云 Ubuntu 22.04 单机数据库底座幂等部署
```

## 3. ECS 与数据盘前置检查

1. ECS 应与应用 ECS 位于相同广州 VPC。安全组不得把数据库端口开放到 `0.0.0.0/0`。
2. 使用阿里云 WorkBench 登录。先只读确认磁盘，不要猜设备名：

   ```bash
   lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS,MODEL,SERIAL
   sudo blkid
   ```

3. 只有同时满足“100 GiB 新购数据盘、无文件系统、无挂载点、云控制台云盘 ID 与实例一致”后，授权运维人员才能格式化。`mkfs` 会销毁目标盘已有数据；任何一项不确定都必须停止。
4. 数据盘挂载为 `/data` 后，在 `/etc/fstab` 使用文件系统 UUID，而不是可能变化的 `/dev/vdX` 名称。重启并验证：

   ```bash
   findmnt /data
   df -hT /data
   ```

5. 创建目录。官方 PostgreSQL 镜像中的 `postgres` 用户 UID/GID 为 999；绑定目录必须可写：

   ```bash
   sudo install -d -o 999 -g 999 -m 0700 /data/postgresql
   sudo install -d -o root -g root -m 0750 /data/tdengine/data /data/tdengine/log
   sudo install -d -o root -g root -m 0700 /data/backups/postgresql /data/backups/tdengine
   ```

## 4. 安装 Docker 与放置代码

按 Docker 官方 Ubuntu 文档安装 Docker Engine 和 Compose 插件，不使用购买页预装的未知版本 Docker/宝塔组件：

- <https://docs.docker.com/engine/install/ubuntu/>
- <https://docs.docker.com/compose/install/linux/>

验证：

```bash
docker version
docker compose version
```

本仓库提供的 `scripts/provision_ecs_databases.sh` 会严格核对 Ubuntu 22.04、
`/dev/vdb -> /data` ext4/UUID 挂载、项目文件和冲突包；随后按 Docker 官方 apt
仓库流程安装 Engine/Compose、创建权限隔离的数据目录和文件秘密、校验回环端口、
拉取固定数据库镜像并等待两个容器健康。它不会卸载冲突包、不会使用便利脚本、
不会把用户加入 Docker 组，任何前置条件不符都会在数据库启动前停止：

```bash
sudo PROJECT_ROOT=/opt/huahai-iot-platform \
  /opt/huahai-iot-platform/scripts/provision_ecs_databases.sh
```

脚本默认 `ALLOW_IMAGE_PULL=0`：它先从 Compose 配置解析固定镜像名，并要求镜像已
存在于本机，然后以 `--pull never` 启动。这样在无公网出口的 ECS 上不会因为重复访问
镜像仓库而失败，也不会意外取得浮动版本。只有在明确允许访问官方镜像仓库且确实需要
下载时，才临时设置 `ALLOW_IMAGE_PULL=1`。

将项目放到 `/opt/huahai-iot-platform`，并确保只有批准的运维账号可修改：

```bash
sudo install -d -o root -g root -m 0755 /opt/huahai-iot-platform
cd /opt/huahai-iot-platform
```

不要从爱买买目录引用代码、数据库或秘密。

## 5. 创建秘密文件

```bash
sudo install -d -o root -g root -m 0700 /opt/huahai-iot/secrets
sudo sh -c 'umask 077; openssl rand -base64 48 | tr -d "\n" > /opt/huahai-iot/secrets/postgres_superuser_password'
sudo sh -c 'umask 077; printf "Rt1!%s" "$(openssl rand -hex 24)" > /opt/huahai-iot/secrets/postgres_runtime_password'
sudo sh -c 'umask 077; printf "Aa1!%s" "$(openssl rand -hex 22)" > /opt/huahai-iot/secrets/tdengine_root_password'
sudo sh -c 'umask 077; printf "Ti1!%s" "$(openssl rand -hex 24)" > /opt/huahai-iot/secrets/test_ingest_token'
sudo chmod 600 /opt/huahai-iot/secrets/*
sudo install -d -o root -g root -m 0700 /opt/huahai-iot/container-secrets
sudo install -o 999 -g 999 -m 0400 \
  /opt/huahai-iot/secrets/postgres_superuser_password \
  /opt/huahai-iot/container-secrets/postgres_superuser_password
sudo install -o 999 -g 999 -m 0400 \
  /opt/huahai-iot/secrets/postgres_runtime_password \
  /opt/huahai-iot/container-secrets/postgres_runtime_password
```

TDengine 只接受规定的密码字符并要求至少 8 位；`Aa1!` 前缀加随机十六进制同时满足大小写、数字和特殊字符类别，且不包含 TDengine 不接受的 `/`。秘密值只进入公司密码库。不要显示、截图、通过聊天发送或写入 `.env`。如文件为空，容器不得启动。Canonical秘密继续保持root-only 0600；PostgreSQL容器只读取位于root-only父目录中的UID/GID 999、0400副本，避免放宽canonical秘密权限或让数据库容器以root运行。

## 6. 配置网络与环境文件

```bash
cd /opt/huahai-iot-platform
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
chmod 0755 sql/postgresql/003_create_runtime_role.sh
```

数据库端口固定绑定回环地址，适合同机 API/接入服务。若未来应用与数据库拆到不同 ECS，不得直接修改本演示 Compose 暴露地址；应另行设计受审的 VPC 私网、安全组来源、独立服务账号、TLS和迁移回滚方案。5432仅供PostgreSQL客户端；TDengine服务优先使用6041 REST，确需原生连接才使用6030。

`POSTGRES_HOST_PORT`、`TDENGINE_NATIVE_HOST_PORT` 和 `TDENGINE_REST_HOST_PORT` 默认分别为 5432、6030、6041；只有本机端口冲突或受控测试环境才修改。容器内部端口不变，应用 `HUAI_POSTGRES_DSN` 和 `HUAI_TDENGINE_URL` 必须同步使用实际主机端口。

## 7. 配置预检与首次启动

```bash
cd /opt/huahai-iot-platform
docker compose --env-file deploy/.env -f deploy/docker-compose.yml config > /tmp/huahai-compose-rendered.yml
if grep -n 'latest\|0\.0\.0\.0' /tmp/huahai-compose-rendered.yml; then
  echo '发现禁止项，停止部署' >&2
  exit 1
fi
docker compose --env-file deploy/.env -f deploy/docker-compose.yml pull
docker compose --env-file deploy/.env -f deploy/docker-compose.yml up -d
docker compose --env-file deploy/.env -f deploy/docker-compose.yml ps
```

注意：上面的 `grep` 命中任一禁止项就会终止当前 shell；必须修正后才能继续。

PostgreSQL 数据目录第一次为空时，官方入口脚本会依次执行 `001_schema.sql`、`002_demo_seed.sql` 和 `003_create_runtime_role.sh`。后两者分别创建明确标识为演示用途的 `aquaculture_station_01` 元数据，以及只继承 ingest/worker/API 权限组的 `huahai_runtime` 登录角色。以后重启不会重复执行初始化目录中的 SQL；已有数据目录升级时必须走经过审核的迁移，不能靠修改初始化文件假装已经生效。

## 8. 初始化并验证 TDengine

固定的 TDengine 3.4.1.6 镜像会在全新数据目录首次启动时执行挂载到 `/docker-entrypoint-initdb.d/` 的 SQL，并写入初始化标记。重启不会重复执行。使用交互式密码提示验证，避免密码进入 shell history 或人工命令参数：

```bash
cd /opt/huahai-iot-platform
docker compose --env-file deploy/.env -f deploy/docker-compose.yml exec tdengine taos -u root -p
```

从公司密码库输入 TDengine 密码后，在 `taos>` 提示符执行：

```sql
show databases;
use huahai_telemetry;
describe telemetry_numeric;
```

必须看到 `huahai_telemetry` 和 `telemetry_numeric`。TDengine 3.4 将 `value` 视为关键字，DDL 使用反引号声明；worker 写入或显式选择该列时也必须安全引用。质量值映射为 `0=GOOD, 1=SUSPECT, 2=BAD, 3=MISSING`，来源映射为 `0=DEVICE, 1=TEST_GENERATOR, 2=MANUAL, 3=LAB, 4=AI_DERIVED`，时间来源映射为 `0=DEVICE_RTC, 1=SERVER_RECEIVE, 2=BACKFILL`。worker还会读取传感器标定版本并拒绝已过标定期限的数值传感器。首次初始化失败时先查看容器日志并修正原因；不要手工创建 `.docker-entrypoint-inited`。SQL 文件仅建立超级表；子表由 worker 按“站点+网关+传感器+v2.1 code”创建。

演示配置暂由文件秘密保护 TDengine `root`；正式环境必须按当前 TDengine 版本权限文档建立仅能写/读 `huahai_telemetry` 的专用账号，并把 `HUAI_TDENGINE_USERNAME`/密码文件切换到该账号。未完成最小权限验证前不得把 6041 开放给其他主机。

## 9. 验证 PostgreSQL

使用 TCP 和密码提示验证，避免本地 peer 认证造成误判：

```bash
docker compose --env-file deploy/.env -f deploy/docker-compose.yml exec postgres \
  psql -h 127.0.0.1 -U huahai_owner -d huahai_iot -W
```

输入 PostgreSQL 秘密后执行：

```sql
\dt iot.*
\du
SELECT count(*) FROM iot.metric_definitions;
SELECT status, count(*) FROM iot.ingest_messages GROUP BY status;
\q
```

首期冻结注册表必须返回 `48`；演示站点、网关和传感器记录必须能与 `002_demo_seed.sql` 对应。接入真实 ED1 前，先建立真实序列号、凭证、网关—站点—传感器绑定并撤销演示入口，不能把演示 `ACTIVE` 记录当成设备认证。

`huahai_ingest`、`huahai_worker`、`huahai_api`、`huahai_ai`、`huahai_inspection`、`huahai_control`、`huahai_backup` 是 `NOLOGIN` 权限组。演示运行时使用 `huahai_runtime`，密码只从文件读取，不使用 `huahai_owner`。正式拆分服务时再分别建立 LOGIN 角色并仅加入所需权限组。病毒病菌、DNA、无抗、药残和饲料检测由 `huahai_inspection` 权限域写入批次检测表与私有 OSS 引用；大屏 API 只有只读权限。

### 9.1 业务 ID 映射

应用生成的 `adv-*`、`feed-plan-*`、`feed-cmd-*` 会原样保存到 `VARCHAR(96)` 主键。API 中的站点字符串（例如 `pond-01`）和网关 `node_id` 不是 PostgreSQL 的内部 UUID；持久化适配器必须先通过 `stations.station_code` 或 `gateways.node_id` 查出 `stations.station_id`，再写 `decision_advice.station_id`。批次字符串同理，先通过 `production_batches.batch_code` 解析内部 `batch_id`。禁止把这些业务字符串直接强制转换为 UUID。

## 10. 健康检查与资源观察

```bash
docker compose --env-file deploy/.env -f deploy/docker-compose.yml ps
docker inspect --format '{{.Name}} {{.State.Health.Status}}' \
  "$(docker compose --env-file deploy/.env -f deploy/docker-compose.yml ps -q postgres)" \
  "$(docker compose --env-file deploy/.env -f deploy/docker-compose.yml ps -q tdengine)"
docker stats --no-stream
df -hT /data
```

两个容器都必须为 `healthy`。2 核 8 GiB 演示机给 PostgreSQL 2 GiB、TDengine 4 GiB 留了系统余量；真实数据量增加前必须压测并重新评估。

## 10.1 启动接入、worker与大屏查询 API

在项目目录创建 Python 虚拟环境并安装：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
set -a
source deploy/.env
set +a
huahai-iot show-config
huahai-iot serve
```

`show-config` 只显示是否已配置文件秘密，不显示秘密值。数据库模式的 `serve` 同时运行：

- `/api/iot/v1/ingest/test` 和测试来源 TCP；
- PostgreSQL inbox；
- inbox worker；
- TDengine 数值查询 API；
- PostgreSQL站点地图/检测摘要查询。

验证：

```bash
curl --fail http://127.0.0.1:8080/healthz
curl --fail http://127.0.0.1:8080/readyz
huahai-iot seed-demo --base-url http://127.0.0.1:8080 \
  --token-file /opt/huahai-iot/secrets/test_ingest_token
curl --fail 'http://127.0.0.1:8080/api/iot/v1/stations/aquaculture_station_01/latest?codes=41206'
```

接入响应 `QUEUED` 只表示 PostgreSQL 已持久化；latest 出现记录才证明 worker 已写入 TDengine。数据库模式故意关闭建议/投喂写接口，直到相关 PostgreSQL 事务适配完成。当前 TCP 也只标记测试来源；真实网关认证尚未实现，不得开放公网 10010。

前台命令只用于首次验收。验收通过后使用受限systemd服务：

```bash
sudo useradd --system --home /nonexistent --shell /usr/sbin/nologin huahai-iot
sudo chown huahai-iot:huahai-iot \
  /opt/huahai-iot/secrets/postgres_runtime_password \
  /opt/huahai-iot/secrets/tdengine_root_password \
  /opt/huahai-iot/secrets/test_ingest_token
sudo chmod 600 \
  /opt/huahai-iot/secrets/postgres_runtime_password \
  /opt/huahai-iot/secrets/tdengine_root_password \
  /opt/huahai-iot/secrets/test_ingest_token
sudo cp deploy/huahai-iot.service.example /etc/systemd/system/huahai-iot.service
sudo systemctl daemon-reload
sudo systemctl enable --now huahai-iot.service
sudo systemctl status huahai-iot.service
journalctl -u huahai-iot.service -n 100 --no-pager
```

`postgres_superuser_password`继续只归root所有。不得把服务用户加入Docker组；数据库容器由运维单独管理。systemd文件固定工作目录、环境文件、非root用户、失败重启、开机自启和基础沙箱。

## 10.2 接入现有 `/screen/` 的同源代理（部署前审查）

[`deploy/nginx-api-locations.conf.example`](../deploy/nginx-api-locations.conf.example) 只包含 API/WSS location，必须合并进现有 `huahainongke.com` HTTPS `server`，不能替换首页或 `/screen/` 配置。执行前备份当前 Nginx 配置，合并后先：

```bash
sudo nginx -t
```

只有语法成功后才能 reload。当前双 ECS 演示环境已采用官网 ECS
`172.17.228.114` → 安全组单源规则 → 物联网 ECS `172.17.228.115:18080` →
`127.0.0.1:8080` 的两层代理，并部署独立 `/screen-api/`；正式 `/screen/` 未修改。
后续变更必须继续运行 `scripts/install_private_api_relay.sh`、
`scripts/deploy_screen_api_stage.sh` 或 `scripts/harden_screen_api_stage.sh` 的锁、回滚和验收门禁。

公网只允许 metrics、overview、stations 及站点 latest/series/inspections/decision-advice GET；
ingest、admin、未知 API 返回404，非GET返回403。官网按公网IP限制REST 5r/s（burst 20）和
WS最多5条；物联网私网层另设20r/s和100条WS总闸。数据库端口与测试TCP不得加入代理。

## 10.3 启用协议展示周期测试生成器

只允许在 `HUAI_ENV=demo` 且 `HUAI_ALLOW_TEST_SOURCE=true` 时启用：

```bash
HUAI_DEMO_GENERATOR_ENABLED=true
HUAI_DEMO_GENERATOR_PROFILE=aquaculture
HUAI_DEMO_GENERATOR_TICK_SECONDS=5
```

当前仅武汉水产站点具有完整 ACTIVE 元数据。生成器按展示数据文档周期产生20项
`TEST_GENERATOR` 事实，19项数值进入 TDengine，`42402` 日龄进入 PostgreSQL 事件。
`QUEUED` 不算完成；部署验收必须同时证明 inbox 全部 `PROCESSED`、worker 无
retry/dead/lost-lease、latest API 保留来源/时间来源、五个端口仍仅回环监听。

`deploy/nginx-api-locations.conf.example` 是 Nginx 与 API 同机示例。官网 ECS 与物联网 ECS
分离时不得原样使用 `127.0.0.1:8080`，必须另行设计只允许官网私网地址访问的中继层。
公开 Nginx 必须拒绝 `/api/iot/v1/ingest/test` 和所有非 GET 业务写请求。

## 10.4 农事预警通知通道配置（预警重做，2026-11-19）

预警通知有三个通道。小程序订阅消息沿用既有 `HUAI_FARM_ALERT_SETTINGS_FILE` 与 `HUAI_FARM_WECHAT_LOGIN_FILE`；服务号与短信为新增，各由一个私密 JSON 文件配置。未配置的通道只产生“未配置”的跳过记录，通知任务照常运行。

**通用要求**：文件必须是普通文件（非符号链接），属主为运行服务用户（API 与通知任务的服务用户），权限 `0600`。以下示例只含占位值，真实值不得写进仓库、文档或日志。

### HUAI_FARM_ALERT_OA_FILE（服务号模板消息）

键必须恰好是 `appid`、`secret`、`template_id`、`field_map`、`miniprogram`，多或少都会启动失败：

```json
{
  "appid": "<OA_APPID>",
  "secret": "<OA_SECRET>",
  "template_id": "<OA_TEMPLATE_ID>",
  "field_map": {"title": "<模板字段名>", "location": "<模板字段名>"},
  "miniprogram": {"appid": "<MINIPROGRAM_APPID>"}
}
```

`field_map` 必须含 `title`、`location`，值为模板里的字段名且互不重复；`miniprogram.appid` 为 `wx` 加 16 位小写十六进制。

### HUAI_FARM_ALERT_SMS_FILE（预警短信）

```json
{
  "template_code": "<SMS_TEMPLATE_CODE>",
  "param_map": {"pond": "<模板变量名>", "metric": "<模板变量名>", "value": "<模板变量名>"},
  "sign_name": "<可选：短信签名>",
  "daily_cap": 200
}
```

`template_code` 与 `param_map` 必填；`sign_name` 与 `daily_cap` 可选（`daily_cap` 为每公司每日（北京时间）上限，整数 1 至 10000，默认 200）。AccessKey 与中转地址不在本文件，复用后台已开通的短信配置。

**硬规则**：设置了 `HUAI_FARM_ALERT_SMS_FILE` 而进程环境里没有有效的 `HUAHAI_PHONE_CONFIG_FILE`（缺失或内容无效）时，整个农事 API 与通知任务都会启动失败（`短信预警需要先开通后台短信服务`）。因此两个变量必须同时出现在 API 与通知任务的环境里；服务号文件内容无效同样启动失败。

### 读取范围

- 只有农事 API 与 `notifications` 任务读取这两个文件（测试提醒由 API 发送）；evaluate、weather 等其他任务不读取。变量写进 `farm-api.env` 与 `farm-notifications.env`（见 `deploy/farm/*.env.example`）。
- **服务号要先有绑定才能发**：配置了 `HUAI_FARM_ALERT_OA_FILE` 只是有了发送通道；人和服务号 openid 的绑定由 2026-11-20 新增的绑定流程写入（默认关闭，开启方法见 §10.5）。没有绑定的人照旧记为“未绑定服务号”跳过。
- 原“开启服务号或短信之前必须先修 M2/M4/M6”已在 2026-11-20 修复（随 §10.5 这一版上线；在它部署之前仍只开小程序订阅消息）。

### 上线步骤（顺序不能变，每步需单独授权）

前提：从干净检出的已提交 SHA 构建 release（不要用带未提交改动的工作区）；新版小程序已提交微信审核并通过（只是先不发布）。新版小程序依赖新接口（`/alerts` 在旧 API 上不存在），所以不能早于新 API 发布；旧版小程序在新 API 上会看到“预警已升级，请更新小程序”，通知点开落在两版都有的 `pages/aiDetection/index`，新版小程序下载好后会提示重启更新。

1. **备份**：按第 11 节做一次全库逻辑备份并核对 SHA-256。
2. **停旧评价器**：`sudo systemctl stop huahai-farm-evaluate`（此后不再产生旧预警事件；旧 API 上的旧规则编辑也会在 005 时被快照，停评价器后请勿再在旧界面改预警规则）。
3. **等旧通知发完**：旧 `huahai-farm-notifications` 保持运行，直到下列查询的 `due_now` 全为 0（或查询无行）：

   ```sql
   -- 以 huahai_owner 执行（可绕过行级安全）；只看真实通知，演练数据不算
   SELECT organization_id,
          count(*) FILTER (WHERE next_attempt_at <= now() + interval '2 minutes') AS due_now,
          count(*) AS pending_total,
          min(next_attempt_at) AS next_due
   FROM farm.pond_alert_outbox
   WHERE status = 'PENDING' AND NOT test_only
   GROUP BY organization_id;
   ```

   `pending_total` 里剩下的未到期行是旧事件的重复提醒，切换后不会再发（新评价器会在持续时间到后重新开出预警并通知）；把这几行的数量记进部署记录即可。005 提交后旧通知任务就再也拿不到旧 outbox 的公司范围，所以必须先发完。
4. **停旧通知任务**：`sudo systemctl stop huahai-farm-notifications`。
5. **在恢复出的备份上试跑 005**：按第 12 节把第 1 步的备份恢复到临时库，在临时库上执行：

   ```bash
   PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot_restore_test \
     -f sql/baseline/next/005_farm_alerts_v2.sql
   ```

   旧规则迁移会把 JSON 转成整数/数值/布尔并受 CHECK 约束，任何一行不合法都会让整个事务回滚（安全，但会阻塞上线），所以先在副本上跑通。持续时间超过 240 分钟的旧规则会被截到 240（新接口与界面的上限）。
6. **生产执行 005**：同样带 `lock_timeout`（005 给 `iot.organizations`、`farm.business_users` 建外键，需要短暂的 SHARE ROW EXCLUSIVE 锁；拿不到锁就失败重试，不要排在长事务后面）：

   ```bash
   PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
     -f sql/baseline/next/005_farm_alerts_v2.sql
   ```

   **切换后永远不要再执行 005**：它的旧规则迁移是 `ON CONFLICT DO NOTHING`，用户在新界面删掉的提醒项会被重新插回来。
7. **新 release 上线（API 与全部用到新预警表的 worker 同一 release）**：给下列单元各加一个 drop-in（写法同 `farm-20261118-redesign-api` 现有 drop-in，`/etc/systemd/system/<单元>.d/zzzz-alerts-v2.conf`，如 `huahai-farm-evaluate.service.d/`，`WorkingDirectory=` 与清空后重设的 `ExecStart=` 指向新 release），然后 `systemctl daemon-reload` 并启动/重启：
   - `huahai-iot-admin.service`（农事 API）
   - `huahai-farm-evaluate.service`、`huahai-farm-notifications.service`
   - `huahai-farm-quality-reports.service`，以及**每一个** `huahai-farm-quality-reports@<实例>.service`（drop-in 放在 `huahai-farm-quality-reports@.service.d/`，对所有实例生效）。旧 release 的报告 worker 读的是已冻结的旧预警表，留在旧 release 会让切换后生成的报告“期间预警清单”一条新预警都没有，且不报错。
   - 建议同时把 weather、lab-documents、pond-map 也切到新 release（它们不碰预警表，不切不影响预警）。
8. **nginx 两层**：把 `deploy/nginx/farm-alerts-v2-routes.conf` 的 14 行粘进 edge 与 relay 两层 `nginx-farm-route-map` 的**第一个** map `$huahai_farm_route_allowed`（各一次）。**不要**粘进 `$huahai_farm_admin_route_allowed`，放错 map 仍是 404。两层分别 `nginx -t` 后 reload；未登录逐条探测这 14 个“方法+路径”，应得到 401/403，而不是 404。
9. **网页**：增量上传管理后台静态文件后切换 `index.html`。
10. **小程序**：发布已审核通过的新版本（开发版上传 → 体验版核对 → 发布）。
11. **重做切换期间的质量报告**：旧报告 worker 在切换窗口内生成的报告缺新预警。把“报告期间与切换窗口有重叠”的报告重新排队（`farm.queue_quality_report`，与 005 触发器同一函数），以 huahai_owner 执行，两个时间按部署记录填写：

    ```sql
    BEGIN;
    SET LOCAL lock_timeout = '5s';
    DO $$
    DECLARE
      r record;
      cutover_start timestamptz := '<第 2 步停旧评价器的时刻，如 2026-11-20 22:00+08>';
      cutover_end   timestamptz := '<第 7 步新报告 worker 启动完成的时刻>';
    BEGIN
      FOR r IN SELECT organization_id, report_id FROM farm.quality_reports
               WHERE time_from <= cutover_end AND time_to > cutover_start
               ORDER BY organization_id, report_id LOOP
        PERFORM set_config('farm.organization_id', r.organization_id::text, true);
        PERFORM farm.queue_quality_report(r.report_id, '预警切换后重做');
      END LOOP;
      PERFORM set_config('farm.organization_id', '', true);
    END $$;
    COMMIT;
    ```

    注意：新报告的期间预警只来自新预警表，重做后切换前的旧预警不再出现在清单里（设计 §10.1 的取舍）；只重做与切换窗口重叠的报告，不要全量重做。

上线后核对：`farm.alert_evaluator_heartbeat` 按间隔更新（多公司时间隔 = 走完一遍公司的用时 + 配置间隔；某轮所有塘都失败时不记心跳，大屏/总览随后显示监测中断）；通知任务公司范围能排空；测试塘持续时间到后开出预警；后台“测试提醒”逐通道返回结果；一份重做的报告列出了新预警。

**预期现象（提前告知用户）**：切换时正在进行的预警会从界面上消失（旧事件已冻结），新评价器从空的计时状态开始，要等满该项的持续时间（默认 5–30 分钟）才会重新开出并通知。

### 回退

1. **先停 API 和全部新 worker**（防止回退期间还有人认领/处理/改设置而丢数据，也让回退脚本的 `DROP TABLE` 不排在 API 的长事务后面）：

   ```bash
   sudo systemctl stop huahai-iot-admin huahai-farm-evaluate huahai-farm-notifications \
     huahai-farm-quality-reports 'huahai-farm-quality-reports@*'
   ```

   停 API 期间后台与小程序预警接口不可用，提前告知用户。
2. **备份新预警数据**（回退脚本会删掉新表，包括用户在新界面改的提醒设置与全部新预警历史）：

   ```bash
   pg_dump -Fc -d huahai_iot -t 'farm.alert*' -f /data/backups/farm-alerts-v2-before-rollback-<时间>.dump
   ```

3. **执行回退脚本**，带 `lock_timeout`（拿不到锁就失败重试，不要排在其他长事务后面）：

   ```bash
   PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
     -f sql/baseline/next/rollback/005_farm_alerts_v2_down.sql
   ```

4. **API 与 worker 回到旧 release 并启动**：删除第 7 步加的 `zzzz-alerts-v2.conf` drop-in（API 回到 `farm-20261118-redesign-api`，evaluate / notifications / quality-reports 及 `huahai-farm-quality-reports@.service.d/` 回到 `farm-20261107`；若 weather、lab-documents、pond-map 也切过，同样删掉它们的 drop-in），然后：

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl start huahai-iot-admin huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports
   # 以及原来在运行的每一个报告实例：sudo systemctl start huahai-farm-quality-reports@<实例>
   ```

   用 `systemctl status` 和 `/proc/<主进程>/cwd` 确认每个单元都跑在旧 release 上；新旧评价器不能同时运行。
5. **网页切回旧 `index.html`**；nginx 新增的 14 行可保留（旧 API 上返回 404）。
6. 预期：旧评价器从切换前的状态继续，切换前仍进行中的旧事件可能再次提醒；在新界面做过的设置丢失（只在第 2 步的备份里）。已发布的新版小程序在旧 API 上读不到预警，需要同时回退小程序版本。

### 上线后观察

- 预警写入偶发 `RETRYABLE_UNAVAILABLE`。005 的报告失效触发器会让评价器/认领/处理事务与报告 worker 争同一批行，Serializable 下偶有重试，已被 3 次重试覆盖；持续出现再排查。
- evaluate 日志里的“预警评价跳过一口塘”（单塘失败）与“预警评价本轮所有塘都失败，不记心跳”（整公司失败）。

## 10.5 预警遗留项清零与服务号绑定（2026-11-20）

本版在 §10.4 已上线的预警之上：修复通知 M2/M4/M6 等遗留项、按公司/预警排队消除并发 503、小程序按塘报修（可带照片）、服务号绑定（**默认关闭**）、设备中心安装向导、旧版功能下线页。数据库新增两个迁移，都只加函数 / 触发器 / 可空列，不改已有数据，可重复执行：

- `sql/baseline/next/006_farm_alerts_backlog.sql`：测试短信计数函数 `farm.alert_test_sms_used`、`farm.alert_logs` 只增不改触发器 `alert_logs_append_only`、`farm.runtime_task_scopes` 通知分支只选到期公司、`farm.device_work_orders.photo_ids` 列。脚本最前面按 `device_work_orders → alert_logs` 顺序取表锁（与“处理 + 报修”事务同序）。
- `sql/baseline/next/007_farm_oa_binding.sql`：`farm.alert_channel_bindings` 加 `appid`、`subscribed`、`checked_at` 三列。
- `sql/baseline/next/008_farm_oa_unbind_notice.sql`：新建 `farm.alert_channel_unbinds`（服务号“被管理员解除”提示，RLS FORCE）。外键会在 `iot.organizations`、`farm.business_users` 上短暂取 SHARE ROW EXCLUSIVE。

**顺序：006 → 007 → 008 → 切代码。新代码在三者都执行之后才能启动**（启动核对缺函数 / 触发器 / 列 / 表即失败，与 005 相同的失败即关闭），即使服务号绑定保持关闭也一样。现行 release 的代码与 006/007/008 兼容，所以迁移可以先于切代码执行。

### 上线步骤（顺序不能变，每步需单独授权）

前提：从干净检出的已提交 SHA 构建 release；新版小程序（0.4.2-rc.20261120）已提交审核，先不发布。

1. **备份**：按第 11 节做一次全库逻辑备份并核对 SHA-256。
2. **依次执行 006、007、008**（以迁移属主身份，各带 `lock_timeout=5s`；拿不到锁或报 `deadlock detected` 就失败，直接重跑该脚本即可，都可重复执行，不要排在长事务后面）：

   ```bash
   PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
     -f sql/baseline/next/006_farm_alerts_backlog.sql
   PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
     -f sql/baseline/next/007_farm_oa_binding.sql
   PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
     -f sql/baseline/next/008_farm_oa_unbind_notice.sql
   ```

   执行后核对（以 huahai_owner）：

   ```sql
   SELECT to_regprocedure('farm.alert_test_sms_used(timestamptz,timestamptz)') IS NOT NULL AS fn,
          EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid='farm.alert_logs'::regclass
                 AND tgname='alert_logs_append_only') AS logs_trigger,
          (SELECT count(*) FROM pg_attribute WHERE attrelid='farm.alert_channel_bindings'::regclass
             AND attname IN ('appid','subscribed','checked_at') AND NOT attisdropped) AS oa_columns,
          to_regclass('farm.alert_channel_unbinds') IS NOT NULL AS unbind_notice;  -- 期望 t, t, 3, t
   ```

3. **新 release 上线**：与 §10.4 第 7 步同样的单元与 drop-in 写法（API `huahai-iot-admin`、`huahai-farm-evaluate`、`huahai-farm-notifications`、`huahai-farm-quality-reports` 及全部 `@` 实例），`systemctl daemon-reload` 后重启；用 `systemctl status` 与 `/proc/<主进程>/cwd` 确认都在新 release。evaluate 与 notifications 也要切：评价器和通知规划会和认领/处理按同一把排队锁协调，新旧混跑时这层协调不生效（不会出错，只是 503 会多）。
4. **nginx 两层（edge 与 relay）**：
   - 把 `deploy/nginx/farm-oa-binding-routes.conf` 的 5 行粘进**第一个** map `$huahai_farm_route_allowed`（两层各一次）：`POST …/organizations/{uuid}/me/alert-channels/wechat-oa/bind-token`、`DELETE …/organizations/{uuid}/me/alert-channels/wechat-oa`、`DELETE …/organizations/{uuid}/alert-recipients/{uuid}/wechat-oa`（后台替人解绑）、`GET /api/iot/farm/v1/oa/bind`、`GET /api/iot/farm/v1/oa/callback`（后两条是公开地址，微信内置浏览器不带登录令牌打开，只凭签名一次性令牌与本浏览器的一次性 Cookie 行事；nginx 不要剥掉 `Set-Cookie` / `Cookie`）。
   - **核对**同一个第一个 map 里已有 `GET …/device-board`、`GET`/`POST …/device-work-orders`、`POST …/device-work-orders/{uuid}/updates`（仓库示例 `deploy/farm/nginx-farm-route-map.conf.example` 已补齐）；缺了就补，否则小程序报修入口 404。
   - 两层分别 `nginx -t` 后 reload。未登录探测：`GET /api/iot/farm/v1/oa/bind` 应得 200 的 HTML（“服务号未开通”），bind-token 与 device 路由应得 401/403，都不能是 404。
5. **网页**：增量上传管理后台静态文件后切换 `index.html`。
6. **小程序**：发布已审核通过的 0.4.2-rc 版本。
7. **env（服务号绑定默认关闭，本步可以不做）**：保持 `farm-api.env` 里不写 `WECHAT_OA_*` 即为关闭。要开启时在 API 的 env 文件（0600，服务用户独占）里写齐四项，只放服务器、不进仓库与文档：

   ```bash
   WECHAT_OA_ENABLED=true
   WECHAT_OA_APP_ID=<服务号AppID，必须与 HUAI_FARM_ALERT_OA_FILE 的 appid 相同>
   WECHAT_OA_APP_SECRET=<服务号AppSecret>
   WECHAT_OA_PUBLIC_ORIGIN=https://<对外域名>
   ```

   缺任何一项、AppID 格式不对、`WECHAT_OA_PUBLIC_ORIGIN` 不是 https、没有配置 `HUAI_FARM_ALERT_OA_FILE`，或 AppID 与服务号预警文件不同，绑定都按“未开通”处理（接口返回 409 `OA_DISABLED`，日志一条警告）。只需重启 API，worker 不读这些变量。开启前先在微信后台完成：服务号“网页授权域名”、小程序“业务域名”（各放校验文件到域名根路径）、服务号 IP 白名单加 API 出口 IP。

绑定流程要点（排查用）：绑定页先显示确认页并在该浏览器写一次性 Cookie（名字 `__Host-oa_bind_<由令牌派生的标识>`，每条绑定链接各一个；Path=`/`、Secure、HttpOnly、SameSite=Lax、不带 Domain、5 分钟——`__Host-` 前缀让兄弟子域无法写入这个 Cookie），点“确认绑定”才跳微信授权；回调只认在同一浏览器确认过的请求，否则显示“请重新打开绑定链接”。本公司已绑给别人的微信不会被转走；被占用时由有“改提醒设置”权限（`iot.alerts.configure`）的人在后台替对方解除，被解除的人在小程序“我的 / 通知方式”看到“已被管理员解除（时间）”，重新绑定后消失。

上线后核对：后台预警认领/处理正常；小程序“我的塘”出现本塘设备与报修入口，报修一条可在设备中心看到；“我的 → 服务号提醒”显示“暂未开通”（未开启时）；评价器心跳照常更新。开启服务号后：小程序打开绑定页 → 确认 → 微信授权 → “绑定成功”，再抽查一条服务号发送行是“已发送”。

### 回退

- **只回退代码**（最常用）：删掉第 3 步的 drop-in 回到上一 release 并重启，网页切回旧 `index.html`。旧代码可以直接跑在含 006/007/008 的库上，**不需要回退数据库**。
- **确实要回退数据库**时，顺序不能变：
  1. 先把 API 与全部 worker 切回旧 release 并确认已在旧 release 上运行（新代码不能在没有 006/007/008 的库上启动）。
  2. 依次执行 008、007、006 的回退（008 回退只删“被管理员解除”提示；007 回退保留绑定本身；006 回退会丢掉报修单上的照片编号，照片本身不删）：

     ```bash
     PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
       -f sql/baseline/next/rollback/008_farm_oa_unbind_notice_down.sql
     PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
       -f sql/baseline/next/rollback/007_farm_oa_binding_down.sql
     PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
       -f sql/baseline/next/rollback/006_farm_alerts_backlog_down.sql
     ```

  3. 若还要回退 005，必须在 006 回退之后，按 §10.4 的回退执行。
- nginx 新增的 5 行可保留（旧 API 上返回 404）；已发布的新版小程序在旧 API 上读不到设备报修与服务号状态，需同时回退小程序版本。

### 上线后观察

- 日志里 503“预警正在更新，请稍后重试”的频率，以及单公司一轮评价的耗时（接近 5 秒就要拆批）。
- 发送行 `reason_code='DISPATCH_BUSY'` 是否长期存在、`DISPATCH_BUSY_GAVE_UP` 是否出现。
- 开启服务号后：发送行里服务号是“已发送”还是“未绑定服务号”。

## 10.6 设备中心探头按自己的数据算状态（2026-11-23）

修复：设备中心（`GET …/device-board`）里每只探头的“最后数据时间 / 数据状态”原来借用所在盒子的最后数据时间，
盒子上别的探头有数据时，一只从没出过数的探头（如气象站）也显示“正常”。改后探头只认**它当前所在盒子 + 配置里的设备编号**
上、**这次安装与盒子这次部署（换塘）开始之后**的数据（读数里冻结了别的已解析实物探头编号的不算），从没数据 → “从未收到数据”；
探头不再回退到盒子的心跳时间。盒子行不变。
上线后设备中心“从未收到数据 / 数据延迟 / 离线”的计数会变多，属预期。

- `sql/baseline/next/009_farm_device_probe_last_data.sql`：新建只读函数 `farm.device_probe_last_data(uuid[])`
  （SECURITY DEFINER，属主 `huahai_farm_iot_read_owner`，只给 `huahai_farm_runtime` 执行，按 `farm.company()` 限定本公司，
  只返回盒子当前站点的读数；实物编号只取已解析的 `collection_provenance.physical_asset_id`，不取可能过期的计划目标）。
  不改表、不动数据，可重复执行，不取表锁。

**顺序：009 → 切代码。** 新代码启动核对缺 `farm.device_probe_last_data(uuid[])` 即失败（`FARM_IOT_READ_CONTRACT_REQUIRED`）。
核对在 `build_farm_service` 里，受影响的是：**`huahai-iot-admin` 主进程（平台后台与农场 API 同一进程，会整个起不来）**，以及
evaluate / notifications / weather / quality-reports / lab-* / pond-map 等全部 farm worker（含 `@` 实例）。
现行 release 与 009 兼容，迁移可先于切代码执行。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/009_farm_device_probe_last_data.sql
```

执行后核对（以 huahai_owner）：

```sql
SELECT r.rolname, p.prosecdef,
       has_function_privilege('huahai_farm_runtime', p.oid, 'EXECUTE') AS runtime_exec,
       has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec
FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
WHERE p.oid = to_regprocedure('farm.device_probe_last_data(uuid[])');
-- 期望 huahai_farm_iot_read_owner, t, t, f
```

回退：先把 `huahai-iot-admin` 与全部 farm worker 切回不依赖 009 的 release 并确认已在旧 release 上运行，再执行
`sql/baseline/next/rollback/009_farm_device_probe_last_data_down.sql`（只删这个函数）。**绝不能先跑 down**：
新代码还在跑时删掉函数，设备中心接口会报错，进程重启后也起不来。只回退代码时不需要回退数据库。

## 10.7 探头型号可读名（2026-11-24）

工作台读数卡片与设备中心里探头的型号原来直接显示 `template_id`（线上多数是 UUID）。新增只读函数按 template_id 取已发布模板
**最新版本**的 `model_name`，显示前去掉“使用说明书”和结尾的“(数字)”。

- `sql/baseline/next/010_farm_sensor_template_model_names.sql`：新建 `farm.sensor_template_model_names(text[])`
  （SECURITY DEFINER，属主 `huahai_farm_iot_read_owner`，只给 `huahai_farm_runtime` 执行，要求有公司上下文，但不按公司过滤：模板目录是平台共享的已发布数据，模板归平台组织）。
  不改表、不动数据，可重复执行，不取表锁。属主对 `iot.sensor_template_versions` 的 SELECT 与只读策略由 065 已授予，无需新增授权。

**顺序：010 → 切代码。** 新代码启动核对缺 `farm.sensor_template_model_names(text[])` 即失败（`FARM_IOT_READ_CONTRACT_REQUIRED`），
影响面同 §10.6（`huahai-iot-admin` 主进程与全部 farm worker）。现行 release 与 010 兼容，迁移可先于切代码执行。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/010_farm_sensor_template_model_names.sql
```

执行后核对（以 huahai_owner），期望 `huahai_farm_iot_read_owner, t, t, f`：

```sql
SELECT r.rolname, p.prosecdef,
       has_function_privilege('huahai_farm_runtime', p.oid, 'EXECUTE') AS runtime_exec,
       has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec
FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
WHERE p.oid = to_regprocedure('farm.sensor_template_model_names(text[])');
```

回退：先把 `huahai-iot-admin` 与全部 farm worker 切回不依赖 010 的 release 并确认已在旧 release 上运行，再执行
`sql/baseline/next/rollback/010_farm_sensor_template_model_names_down.sql`（只删这个函数）。**绝不能先跑 down。**

## 11. 备份

```bash
sudo chmod 0750 scripts/backup_postgresql.sh scripts/backup_tdengine.sh
sudo ENV_FILE=/opt/huahai-iot-platform/deploy/.env \
  /opt/huahai-iot-platform/scripts/backup_postgresql.sh
sudo ENV_FILE=/opt/huahai-iot-platform/deploy/.env \
  /opt/huahai-iot-platform/scripts/backup_tdengine.sh
```

脚本会：

- 使用互斥锁，拒绝并发运行；
- 写入临时路径，成功校验后才原子改名；
- 生成 SHA-256 文件；
- 默认保留 14 天；
- TDengine 密码通过交互 stdin 从 Docker secret 传给 `taosdump`，不进入 argv；
- `OSS_UPLOAD_ENABLED=1` 时明确失败并保留本地备份，因为 v1 只有 OSS 接口占位，不能假装上传成功。

本地备份和云盘快照都不是异机备份。在 OSS 私有 Bucket、RAM 最小权限和上传实现完成前，演示数据仍存在单机故障风险。

建议的 cron（时间错开）：

```cron
15 3 * * * ENV_FILE=/opt/huahai-iot-platform/deploy/.env /opt/huahai-iot-platform/scripts/backup_postgresql.sh >>/var/log/huahai-postgresql-backup.log 2>&1
45 3 * * * ENV_FILE=/opt/huahai-iot-platform/deploy/.env /opt/huahai-iot-platform/scripts/backup_tdengine.sh >>/var/log/huahai-tdengine-backup.log 2>&1
```

## 12. 恢复演练（必须在临时库执行）

PostgreSQL：先创建独立临时数据库，再把备份复制进容器并交互输入密码。不要覆盖 `huahai_iot`。

```bash
docker compose --env-file deploy/.env -f deploy/docker-compose.yml cp \
  /data/backups/postgresql/huahai_iot_YYYYMMDDTHHMMSSZ.dump postgres:/tmp/restore.dump
docker compose --env-file deploy/.env -f deploy/docker-compose.yml exec postgres \
  createdb -h 127.0.0.1 -U huahai_owner -W huahai_iot_restore_test
docker compose --env-file deploy/.env -f deploy/docker-compose.yml exec postgres \
  pg_restore -h 127.0.0.1 -U huahai_owner -W -d huahai_iot_restore_test \
  --no-owner --no-acl /tmp/restore.dump
```

TDengine：把归档解压到 `/data/backups/tdengine/restore-test`，通过交互密码运行 `taosdump -p -i`。恢复目标命名与隔离必须先由运维确认；不能直接覆盖当前库。

每季度至少验证表数、时间范围、记录数和抽样哈希。只有“已能恢复”才算备份验收通过。

## 13. 停止、升级和故障处理

正常停止：

```bash
docker compose --env-file deploy/.env -f deploy/docker-compose.yml stop
```

禁止使用 `down -v`，也禁止手工删除 `/data/postgresql` 或 `/data/tdengine`。升级前必须：

1. 完成本地逻辑备份和异机副本；
2. 完成快照；
3. 阅读 PostgreSQL/TDengine 对应版本升级说明；
4. 在临时环境恢复验证；
5. 修改固定镜像标签，不能改为 `latest`；
6. 记录回滚点并经批准后执行。

## 14. 官方依据

- PostgreSQL 16 当前维护版本公告：<https://www.postgresql.org/about/news/postgresql-186-1711-1615-1519-1424-and-19-beta-3-released-3365/>
- PostgreSQL 官方 Docker 镜像：<https://hub.docker.com/_/postgres>
- TDengine Docker 部署及密码文件/健康检查：<https://docs.tdengine.com/operations-and-tooling/operations/deployment/docker/>
- TDengine 社区镜像标签：<https://hub.docker.com/r/tdengine/tsdb/tags>
- TDengine taosdump：<https://docs.tdengine.com/operations-and-tooling/tools/taosdump/>

部署完成只证明两个数据库服务和初始 schema 可运行，不证明网关、接入、AI、大屏或自动投喂链路已经完成。
