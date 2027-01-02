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
- evaluate 日志里的“预警评价跳过一口塘”（单塘失败）与“预警评价本轮所有塘都失败，不记心跳”（整公司失败）。“预警评价按基地取读数出错，这一批改为逐塘取”只是这一轮变慢，预警结果不受影响；一直出现时，看同一时刻有没有“跳过一口塘”，有就查那口塘为什么读不了。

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

### 10.6.1 本次发布的整条迁移顺序（生产现状 001–005 → 023）

> **2026-11-25 已上线（北京时间 01:18–01:35）**：生产实际已在 009（006–009 由 2026-11-20 / 11-23 两次发布执行，本节下面“只执行到 005”是写稿时的错误判断），
> 本次只执行 010–023 + 024，一次切代码（release `farm-20261124-usersys`，3651f36）。
> **教训：010 与 023 改了历史投影契约里登记指纹的 4 个权限函数**（`farm.can_read_unit`、`iam.company_full_access_active`、
> `iam.company_member_access_allowed`、`iam.company_permission_owner_active`），`huahai-history-indexer` 随即 `CONTRACT_MISMATCH` 自停、
> 趋势读取不可用（本机没有历史库，验收未覆盖）。由 **024** 复核后重新批准新指纹、并让契约哈希把新指纹映射回旧值（哈希不变、已建历史不重建）。
> **以后任何迁移改到 `farm.history_projection_contract` 登记的函数 / 表权限 / 触发器，都要在同一批带上重新批准，并在发布后看一眼该进程。**
> 回退 010 / 023 之前先执行 `rollback/024_history_contract_reapprove_down.sql`。

**生产库现状（写稿时的判断，已证实有误，见上）：`sql/baseline/next/` 只执行到 005**（§10.4）。§10.5、§10.6 的 006–009 和用户系统简化六期的 010–023 都还没上生产。
本次发布**只切一次代码**，006→023 按编号依次执行；§10.5–§10.12 各节说的“切代码”在本次发布里都是同一次切换。
各节写的“旧代码兼容”：006–011 是拿现行生产 release 核对的（010–012 用 23f8fd8 实测）；012 之后都是拿上一期代码在本机核对的，
**没有拿现行生产 release 核对过**。所以分两段执行：

| 段 | 迁移 | 什么时候执行 | 依据 |
|---|---|---|---|
| A（可提前） | 006 → 007 → 008 → 009 → 010 → 011 | 切代码前任意时间；执行后旧代码照常跑 | §10.5、§10.6、§10.7.2：现行 release 与 006–011 兼容 |
| B（维护窗口，连着做） | 012 → 013 → 014 → 015 → 016 → 017 → 018 → 019 → 020 → 021 → 022 → 023 → **立即切代码** | 同一个窗口里一口气执行完，紧接着切代码 | 012、019 要“紧挨着切代码”（§10.7.2、§10.10.2）；013 会改职责数据（§10.8.1）；新代码依赖其中每一个迁移 |

- **A 段之前**：按第 11 节做全库逻辑备份并核对 SHA-256；在备份恢复出的临时库上把 006→023 整条试跑一遍（`ON_ERROR_STOP`，每个都要成功）。
  本机测试库（线上结构基线 + 001–022）上整条执行成功，021 / 022 的回退与重新执行各做过一次（2026-11-24）；023 在其上执行、回退、再执行（两次）各一次成功（2026-11-24）。
- **B 段之前（窗口开始前，只读）**：把各节“上线前只读检查”里**看数据、要人过目的部分**先跑完交给用户：10.7.4 全部、10.8.1（现有人员名单——
  **用户确认要删的人在 013 之前办完**）、10.10.1 的 (c)(d)(e)、10.11.1 的 (c)、10.12.1 的 (c)(d)。
  **核对“依赖函数在不在”的部分**（10.10.1 (a)、10.11.1 (a)、10.12.1 (a)）要等前面的迁移执行后才会对，放在窗口里、执行对应迁移之前跑。
- **B 段命令**（以迁移属主身份；每个都带 `lock_timeout=5s`，拿不到锁或 `deadlock detected` 就失败停下，不要排在长事务后面）：

  ```bash
  for f in 012_farm_phone_claim 013_role_system 014_role_farm 015_role_backend 016_role_settings \
           017_qr_login 018_member_stop_sessions 019_member_management 020_login_records \
           021_screen_viewer_role 022_screen_accounts 023_screen_account_pond_reads; do
    PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
  done
  ```

  中途失败：查清原因后**从失败的那个开始**接着跑（每个都可重复执行），两条例外：**永远不要再执行 005**（§10.4）；**014 执行过之后不要重跑 013**，
  万一重跑了，再跑一次 014（§10.8.2）。全部执行后依次跑 10.7.2、10.8.2、10.9.2、10.10.2、10.11.2、10.12.2 的执行后核对
  （10.8.2 写的职责数“7”在 021 之后是 **8**，`role_default_items` 多一行“只看大屏 1”）。
- **切代码**：API `huahai-iot-admin`（含农事路由，同一进程）与**全部** farm worker（evaluate、notifications、weather、quality-reports、lab-*、pond-map 及全部 `@` 实例）
  一起切到新 release，admin-web 静态资源同时切；用 `systemctl status` 与 `/proc/<主进程>/cwd` 确认都在新 release。
  缺 006–009 任何一个，新代码启动即失败（§10.5、§10.6）；010–023 按代码看没有启动核对，缺了是对应功能报错，所以 **B 段全部成功才切**。
- **Nginx**：§10.5 第 4 步、10.7.3、10.8.3、10.9.3、10.10.3、10.11.3（含要**删除**的行）、10.12.3 一并同步到边缘与中继两台现网 map，
  与切代码同时 `nginx -t && nginx -s reload`。
- **小程序**：API 切好之后再发布，发布哪个版本由用户定。
- **整条回退**：先回代码（API、全部 worker、admin-web，必要时小程序），再按 **023 → 022 → 021 → … → 006** 的相反顺序执行各自的 `rollback/*_down.sql`，
  每个迁移的注意事项见所在小节（023 必须在 022 之前回退；021 / 013 有成员用着对应职责时拒绝回退；022 回退停用全部大屏幕账号；020 回退删登录记录；012 / 013 / 019 改过的数据不还原）。
  只回代码不回数据库：对 006–011 已核对安全，012 之后没有拿现行生产 release 核对。

## 10.7 用户系统简化第一期：开通公司与公司超级管理员（2026-11-23，已上线 2026-11-24）

内容：平台一步开通公司（名称 + 超级管理员姓名 + 手机号）、公司超级管理员（影子后台账号 `sms_<手机号摘要>`）、
短信 / 手机号 + 密码登录对公司超级管理员开放、登录路径不再要求身份验证器、小程序验证手机号后认领预建人员并直接进入。
设计 `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md`，本机验收 `docs/plans/USER_SYSTEM_PHASE1_ACCEPTANCE_20261123.md`。
分支：平台 `claude/user-system-simplify`，小程序 `claude/mini-user-system-p1`。

### 10.7.1 前提

- **短信配置是开通的前提**：API 进程环境里没有有效的 `HUAHAI_PHONE_CONFIG_FILE` 时，`POST /organizations/open` 与
  加超级管理员返回 503 `SMS_UNAVAILABLE`（“短信服务未配置，暂时不能开通”）——手机号摘要用这份配置里的密钥算；
  公司超级管理员的电脑短信登录、小程序绑定手机号（认领）也都走这份配置。现网后台短信已开通，切代码前确认文件仍在、内容有效。
- **身份验证器开关两处必须一起动**：数据库 `iam.security_policy.require_mfa`（010 建表，默认 `false`）与 Python 侧
  `src/huahai_iot_admin/production.py` 里写死的 `AdminSettings(require_login_mfa=False)`、`load_phone_runtime(require_mfa=False)`、
  `build_farm_runtime(require_mfa=settings.require_login_mfa)`。只改一边会出现“数据库认为不需要、登录页仍要求”或反过来的
  不一致。要重新打开验证器：先改代码三处为 `True` 并发布，再 `UPDATE iam.security_policy SET require_mfa=true;`；关闭顺序相反。
- 部署前在生产库**只读**跑 10.7.4 的核对 SQL，结果记下来再部署（以 `huahai_owner` 执行：表都是 FORCE RLS）。

### 10.7.2 顺序

**010 → 011 → 012 → 切代码（API、admin-web）→ 小程序提审 / 发布**（012 与切代码紧挨着做，见下）。
三个迁移都只加或放宽、可重复执行（重复执行只出 NOTICE）；现行 release 与 010–012 兼容（旧代码不调用新函数），
所以迁移可先于切代码执行。新代码依赖 011 / 012 的函数，**不能先切代码**。

本机实测（旧代码 23f8fd8 跑在已执行 010–012 的库上）：admin、yongxing、公司负责人按 0.4.2-rc 方式走的 41 步接口与改动前逐条一致。
唯一差别：012 放宽了 `farm.phone_in_use_by_other`，旧代码里新微信去绑定一个**已属于别人**的手机号时，不再得到原来的“手机号已被使用”，
而是被唯一索引拦下、返回 409 `VERSION_CONFLICT`（“记录或有效范围已变化…”），数据不变。所以 **012 紧挨着切代码执行**
（010、011 可以提前），把这个窗口压到最短。

```bash
for f in 010_iam_mfa_policy 011_company_opening 012_farm_phone_claim; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
```

执行后核对（以 `huahai_owner`）：

```sql
SELECT iam.mfa_required();                                                    -- 期望 f
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('admin_rpc.open_company(text,text,text,text,text,uuid)'),
  to_regprocedure('admin_rpc.add_company_super_admin(uuid,text,text,text,text,uuid)'),
  to_regprocedure('admin_rpc.list_company_super_admins(uuid)'),
  to_regprocedure('admin_rpc.find_user_by_phone_hash(text)'),
  to_regprocedure('farm.claim_person_by_phone(text)'),
  to_regprocedure('farm.phone_claim_outcome(text)'));                         -- 期望 6
SELECT to_regclass('farm.person_claim_events') IS NOT NULL;                   -- 期望 t
SELECT r.rolname, r.rolsuper OR r.rolbypassrls AS can_read_all
FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
WHERE p.oid = to_regprocedure('farm.claim_person_by_phone(text)');           -- 期望 huahai_owner, t
```

切代码：API（含 farm 路由，同一进程）与 admin-web 静态资源一起切；admin-web 需要包含本期三个修复提交
（短信登录带功能权限、人员页停用被拒有说明、去掉“验证器 / 最高负责人”文字），否则公司超级管理员短信登录后会落到“基地大屏目录”。
小程序：API 切好后再提审 `claude/mini-user-system-p1`；旧版小程序（0.3.13 / 0.4.2-rc）在新后端上照常可用
（认领后旧令牌 401，重新微信登录即落到被认领的人），所以小程序可以晚于后端发布。

### 10.7.3 Nginx

管理后台按精确方法 / 路径放行（`$huahai_admin_route_allowed`，边缘与 IoT 两台都要加）。本期新增 4 条，已写进
`deploy/nginx-admin-route-map.conf.example`，把这几行同步到两台的现网 map 并 `nginx -t && nginx -s reload`：

```nginx
    "~^POST:/api/iot/admin/v1/organizations/open$" 1;
    "~^GET:/api/iot/admin/v1/organizations/[A-Za-z0-9_.:-]{1,128}/super-admins$" 1;
    "~^POST:/api/iot/admin/v1/organizations/[A-Za-z0-9_.:-]{1,128}/super-admins$" 1;
    "~^POST:/api/iot/admin/v1/auth/password/set$" 1;
```

小程序侧没有新路由（`POST /me/phone` 只是多返回 `data.session`）。但 `GET /me/phone`、`POST /me/phone/codes`、`POST /me/phone`
不在仓库的 `deploy/farm/nginx-farm-route-map.conf.example` 里，部署前到两台现网的 `$huahai_farm_route_allowed` 确认这三条已在
（现网 0.4.2-rc 已在用；若缺，补上再切代码）。

### 10.7.4 部署前只读核对（生产库，以 `huahai_owner` 执行，结果记入部署记录）

```sql
BEGIN READ ONLY;
-- (a) iam 侧在任公司负责人里没有登记验证器的人：010 一执行，他们就成为有效的公司超级管理员（设计如此，先过目）
SELECT org.name AS company, o.organization_id, u.login_name, u.display_name, u.status, u.mfa_status,
       EXISTS (SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id = u.user_id
               AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL) AS has_confirmed_totp
FROM iam.company_permission_owners o
JOIN iam.admin_users u USING (user_id)
JOIN iot.organizations org USING (organization_id)
WHERE o.state = 'ACTIVE'
  AND (u.mfa_status <> 'ENROLLED' OR NOT EXISTS (
        SELECT 1 FROM iam.admin_mfa_credentials c WHERE c.user_id = u.user_id
        AND c.confirmed_at IS NOT NULL AND c.revoked_at IS NULL))
ORDER BY org.name, u.login_name;

-- (b) 已关联农事人员的在任负责人，其本公司成员行不是 COMPANY_ADMIN + ACTIVE（或没有成员行）
SELECT org.name AS company, u.login_name, b.user_id AS person_id, b.display_name,
       m.role_code, m.status AS member_status, m.scope_mode
FROM iam.company_permission_owners o
JOIN iam.admin_users u USING (user_id)
JOIN iot.organizations org USING (organization_id)
JOIN farm.business_users b ON b.linked_admin_user_id = o.user_id
LEFT JOIN farm.company_memberships m ON m.user_id = b.user_id AND m.organization_id = o.organization_id
WHERE o.state = 'ACTIVE'
  AND (m.membership_id IS NULL OR m.role_code <> 'COMPANY_ADMIN' OR m.status <> 'ACTIVE')
ORDER BY org.name, b.display_name;

-- (b2) 同类参考：微信侧在任负责人（未关联后台账号，如公司负责人）的成员职责（成员职责不是 COMPANY_ADMIN 时仍是负责人）
SELECT org.name AS company, b.user_id AS person_id, b.display_name, m.role_code, m.status AS member_status, m.scope_mode
FROM farm.company_permission_owners p
JOIN farm.business_users b ON b.user_id = p.user_id
JOIN farm.company_memberships m ON m.membership_id = p.membership_id
JOIN iot.organizations org ON org.organization_id = p.organization_id
WHERE p.state = 'ACTIVE' AND b.linked_admin_user_id IS NULL
ORDER BY org.name, b.display_name;

-- (c) 在用成员与微信侧负责人里没有手机号的人：开通 / 加超管 / 小程序认领都按手机号对人，这些人对不上（含公司负责人）
SELECT org.name AS company, b.user_id AS person_id, b.display_name, m.role_code,
       b.linked_admin_user_id IS NOT NULL AS has_backend_account,
       EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = b.user_id) AS has_wechat,
       EXISTS (SELECT 1 FROM farm.company_permission_owners p WHERE p.user_id = b.user_id
               AND p.organization_id = m.organization_id AND p.state = 'ACTIVE') AS wechat_side_owner
FROM farm.company_memberships m
JOIN farm.business_users b ON b.user_id = m.user_id
JOIN iot.organizations org ON org.organization_id = m.organization_id
WHERE m.status = 'ACTIVE' AND b.status = 'ACTIVE' AND b.phone IS NULL
ORDER BY wechat_side_owner DESC, org.name, b.display_name;

-- (d) 角色属性：huahai_owner 必须是超级用户或 BYPASSRLS，否则 012 的认领函数一律拒绝（CLAIM_UNAVAILABLE）
SELECT rolname, rolsuper, rolbypassrls
FROM pg_roles WHERE rolname IN ('huahai_owner', 'huahai_admin_rpc_owner', 'huahai_farm_runtime', 'huahai_admin_login')
ORDER BY rolname;

-- (e) 只有 iam 侧任命、没有农事人员的旧负责人：“最后一位超级管理员”判定会把他们算进去，但超级管理员名单里看不到
SELECT org.name AS company, u.login_name, u.display_name, u.status, o.appointed_at
FROM iam.company_permission_owners o
JOIN iam.admin_users u USING (user_id)
JOIN iot.organizations org USING (organization_id)
WHERE o.state = 'ACTIVE'
  AND NOT EXISTS (SELECT 1 FROM farm.business_users b WHERE b.linked_admin_user_id = o.user_id)
ORDER BY org.name, u.login_name;
ROLLBACK;
```

（本机已在测试库上执行过这组语句，确认语法与列名；生产结果须现场跑。）

### 10.7.5 回退

先回代码，再回数据库：把 API 与 admin-web 切回不依赖 011 / 012 的 release（小程序已发布的新版本可留着：
它对旧后端只是拿不到 `data.session`，按旧流程重新登录），然后**按 012 → 011 → 010 的顺序**执行：

```bash
for f in 012_farm_phone_claim 011_company_opening 010_iam_mfa_policy; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/${f}_down.sql || break
done
```

- 012 回退：恢复 004 版 `farm.phone_in_use_by_other`，删两个认领函数与 `farm.person_claim_events`（**认领记录随表删除**；
  已发生的认领 / 换绑 / 合并数据——微信身份归属、成员关系、退役的空白记录——保留不回退）。
- 011 回退：删新函数与成员表触发器，原样恢复 `farm.reset_linked_member_access`；**已开通的公司、人员、影子账号、负责人行全部保留**
  （旧代码看得到这些公司和人，影子账号无法再用短信 / 手机号 + 密码登录）。
- 010 回退：8 处检查恢复原函数体、删开关表；回退后没登记验证器的负责人重新失效（与 10.7.4 (a) 的名单一致）。
- 只回代码不回数据库也安全（旧代码不调用新函数）；只回数据库不回代码不行（新代码依赖 011 / 012）。

## 10.8 用户系统简化第三期：职责体系（2026-11-24，已上线 2026-11-24）

内容：7 个职责与 13 类权限清单入库（`farm.role_default_items`）、平台“职责设置”页（改默认，全平台立即生效）、公司超级管理员“个人调整”、
电脑后台权限按职责派生、所有在用成员可用手机号短信登录电脑（第一次登录自动建账号）、小程序职责选择 7 / 6 个。
设计 `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md`，计划 `docs/plans/USER_SYSTEM_PHASE3_PLAN_20261124.md`，
本机验收 `docs/plans/USER_SYSTEM_PHASE3_ACCEPTANCE_20261124.md`（**有 1 项缺陷待决，见验收记录“发现”一节，上线前先处理**）。
分支：平台 `claude/user-system-simplify`；小程序 `claude/mini-user-system-p1`（第三期提交 1b43605、830d806；分支上之后还有别期的提交，发布哪个版本由用户定）。
本节接在 10.7（第一期）之后：010–012 必须已执行。

### 10.8.1 前提与上线前只读检查

- 先执行 10.7 的前提（短信配置、验证器开关两处一致）。电脑短信登录对所有成员开放后，短信配置失效 = 所有成员进不了电脑后台，切代码前再确认一次。
- **现有人员（设计稿 §11-17）**：不做权限迁移；线上除 admin 外基本没有真实人员，上线时如还有其他人员，**直接删除，但执行前必须把名单给用户确认**。
  所以部署前先跑下面的**只读**名单，把结果交给用户；**用户确认之前不删任何一行**（本文不提供删除语句，删除另行办理）。
  注意名单里很可能还有 10.7.4 提到的公司负责人、yongxing（旧后台账号 yongxing 不是成员，但属“除 admin 外的人员”，是否保留由用户定）。
- 013 会改数据（不可自动还原）：`PHOTO_MANAGER` 成员 → `FARMER`；没有有效公司超级管理员任命的 `COMPANY_ADMIN` 成员 → `MANAGER` + 全公司范围。
  下面的名单第 (b) 项就是这两类人，执行前过目。

```sql
-- 以 huahai_owner 执行（表都是 FORCE RLS）。全部只读。
BEGIN READ ONLY;
-- (a) 除 admin 外的人员：农事人员（含是否在公司里有成员关系、是否有手机号 / 微信 / 关联的后台账号）
SELECT b.user_id AS person_id, b.display_name, b.status, b.phone IS NOT NULL AS has_phone,
       EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = b.user_id) AS has_wechat,
       a.login_name AS linked_backend_login,
       coalesce(string_agg(org.name || '·' || m.role_code || '·' || m.status, '；' ORDER BY org.name), '（无公司成员关系）') AS memberships
FROM farm.business_users b
LEFT JOIN iam.admin_users a ON a.user_id = b.linked_admin_user_id
LEFT JOIN farm.company_memberships m ON m.user_id = b.user_id
LEFT JOIN iot.organizations org ON org.organization_id = m.organization_id
WHERE coalesce(a.login_name, '') <> 'admin'
GROUP BY b.user_id, b.display_name, b.status, b.phone, a.login_name
ORDER BY b.display_name;

-- (a2) 除 admin 外的旧后台账号（没有关联农事人员的，如 yongxing）
SELECT u.login_name, u.display_name, u.status,
       (SELECT string_agg(r.role_code, ',') FROM iam.user_roles ur JOIN iam.roles r USING (role_id)
        WHERE ur.user_id = u.user_id AND (ur.valid_until IS NULL OR ur.valid_until > now())) AS roles
FROM iam.admin_users u
WHERE u.login_name <> 'admin' AND NOT EXISTS (SELECT 1 FROM farm.business_users b WHERE b.linked_admin_user_id = u.user_id)
ORDER BY u.login_name;

-- (b) 013 会改职责的成员：PHOTO_MANAGER（改 FARMER）与没有有效超管任命的 COMPANY_ADMIN（改 MANAGER + 全公司）
SELECT org.name AS company, b.display_name, m.role_code, m.status, m.scope_mode,
       EXISTS (SELECT 1 FROM iam.company_permission_owners o JOIN iam.admin_users u USING (user_id)
               JOIN farm.business_users bb ON bb.linked_admin_user_id = u.user_id
               WHERE bb.user_id = m.user_id AND o.organization_id = m.organization_id AND o.state = 'ACTIVE')
       OR EXISTS (SELECT 1 FROM farm.company_permission_owners p WHERE p.user_id = m.user_id
                  AND p.organization_id = m.organization_id AND p.state = 'ACTIVE') AS has_owner_appointment
FROM farm.company_memberships m
JOIN farm.business_users b ON b.user_id = m.user_id
JOIN iot.organizations org ON org.organization_id = m.organization_id
WHERE m.role_code IN ('PHOTO_MANAGER', 'COMPANY_ADMIN')
ORDER BY org.name, b.display_name;
ROLLBACK;
```

（语句在本机测试库上写成，未对生产跑；生产结果须现场确认。）

### 10.8.2 顺序

**013 → 014 → 015 → 016 → 018 → 切代码（API、admin-web）→ 小程序发布**。这些迁移只新增或放宽、可重复执行（重复执行只出 NOTICE）。
018（验收 F5，停用成员立即退出：成员停用当下作废其小程序会话与电脑会话，还在别家公司在用的人只作废本公司小程序会话）依赖 015，与代码无依赖，可与 016 同批执行。

```bash
for f in 013_role_system 014_role_farm 015_role_backend 016_role_settings 018_member_stop_sessions; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
```

- **013 不能在 014 之后重跑**：014 改了 013 写入的清单镜像（“看设备状态”的农事码）；重跑 013 会把镜像写回旧值，需再跑一次 014。
- 依赖：014 / 015 / 016 都依赖 013；015 还依赖 010（`iam.mfa_required`）与 011。**新代码依赖 013–016 的函数，不能先切代码。**
- 迁移先于切代码有一个短窗口：旧代码仍在跑时 013 已把职责数据改了（PHOTO_MANAGER 已是 FARMER、无任命的 COMPANY_ADMIN 已是 MANAGER，
  旧代码都认识这两个职责），014 把两个农事 SQL 读者改按职责默认判定，新职责在窗口内没有人用。窗口越短越好，四个迁移执行完立即切代码。
- 执行后核对（以 `huahai_owner`）：

```sql
SELECT count(*) FROM farm.role_definitions;                                    -- 期望 7
SELECT role_code, count(*) FROM farm.role_default_items GROUP BY 1 ORDER BY 1; -- 期望 7 行：公司超级管理员 77、场长 36、技术员 17、养殖员 14、仓管员 15、设备员 15、只看 8
SELECT count(*) FROM farm.permission_items;                                    -- 期望 77（清单项数）
SELECT farm.role_allows_farm('FARMER', 'iot.alerts.handle'),
       farm.role_allows_farm('OBSERVER', 'repairs.report');                    -- 期望 t, f
SELECT permission_code, platform_only FROM iam.function_permission_catalog
WHERE permission_code IN ('audit:read','audit:export','admin_job:read','admin_job:create');  -- 期望 4 行全 t（生产库有目录数据；本机空库无行）
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('iam.farm_member_permission(uuid,uuid,text)'),
  to_regprocedure('admin_rpc.ensure_member_shadow_account(text,text,text)'),
  to_regprocedure('admin_rpc.list_role_definitions()'));                       -- 期望 3
```

- 切代码：API（含 farm 路由，同一进程）与 admin-web 静态资源一起切。小程序：API 切好后再发；旧版小程序在新后端上照常可用
  （职责选择读不到清单时用内置 6 个职责）。

### 10.8.3 Nginx

管理后台与农事各加几条（已写进 `deploy/nginx-admin-route-map.conf.example`、`deploy/farm/nginx-farm-route-map.conf.example`），
同步到两台现网的 map 并 `nginx -t && nginx -s reload`：

- 管理后台 5 条：`GET /permission-items`、`GET /role-definitions`、`PUT /role-definitions/{role}`、`POST /role-definitions/{role}/preview`、
  `GET /role-definitions/{role}/events`（`role` 段 `[A-Z_]{1,32}`）。
- 农事 3 条：`GET /role-definitions`、`GET` 与 `PUT /organizations/{org}/members/{membership}/adjustments`。

### 10.8.4 回退

先回代码，再回数据库：API 与 admin-web 切回第一期 release，然后**按 018 → 016 → 015 → 014 → 013 的顺序**执行（018 回退只删触发器，已作废的会话不恢复）：

```bash
for f in 018_member_stop_sessions 016_role_settings 015_role_backend 014_role_farm 013_role_system; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/${f}_down.sql || break
done
```

- **013 回退会被拒绝**（`ROLE_SYSTEM_ROLLBACK_BLOCKED`）如果已有成员使用 TECHNICIAN / WAREHOUSE / EQUIPMENT / OBSERVER：先由人决定这些人改回哪个旧职责，
  再回退；回退里不会悄悄改人。013 的数据迁移（PHOTO_MANAGER → FARMER、无任命的 COMPANY_ADMIN → MANAGER）**不还原**，这些人在旧职责下照常可用。
- 016 回退：已改的职责默认、版本与变更记录保留，不还原。015 回退：不删已建的成员影子账号、手机号身份与公司范围
  （回退后它们按 VIEWER 旧口径计算，需要时由平台另行停用）。014 回退：原样恢复两个农事函数与“看设备状态”镜像，须先于 013。
- 只回代码不回数据库也安全；只回数据库不回代码不行（新代码依赖这些函数）。

## 10.9 用户系统简化第二期：电脑后台微信扫码登录（2026-11-24，已上线 2026-11-24）

内容：电脑后台登录页默认显示二维码，用微信“扫一扫”打开小程序“确认登录电脑后台”，点确认后电脑自动进入（同一个人、同样权限）；
小程序首次登录姓名可一键填入微信昵称。迁移 017。
设计 `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md`，计划 `docs/plans/USER_SYSTEM_PHASE2_PLAN_20261124.md`，
本机验收 `docs/plans/USER_SYSTEM_PHASE2_ACCEPTANCE_20261124.md`（6 / 6 通过；**没有用真实微信和真实小程序码验证**）。
分支：平台 `claude/user-system-simplify`；小程序 `claude/mini-user-system-p1`（扫码确认页 9a03980、c00abc7、f5b459f，昵称 a969ad7；分支上还有别期的提交，发布哪个版本由用户定）。

### 10.9.1 前提

- **第三期的 013–016 必须已执行**：确认后服务端用 015 的 `admin_rpc.ensure_member_shadow_account` 为这个人建 / 找电脑账号。
- **手机号密钥（`HUAHAI_PHONE_CONFIG_FILE`）必须在 API 进程环境里有效**：算手机号摘要用它；没有时“全新成员第一次扫码”确认后得到 403 `QR_ACCOUNT_UNAVAILABLE`。10.7.1 已要求，这里再确认一次。
- **登录和 10.8 的结论一样**：短信配置失效时，扫码对没有电脑账号的人同样失效；已有账号的人不受影响。

### 10.9.2 顺序与回退

**017 与 018 同批**（都只依赖 015 及之前，互不依赖；先执行 013–016，见 10.8.2）：**…→ 016 → 017 → 018 → 切代码（API、admin-web）→ 小程序发布**。
017 只新增（一张表 + 若干函数），可重复执行。**新代码依赖 017：不能先切代码**（没有 017 时数据库函数不存在，按代码推断创建二维码会得到 503“扫码登录暂时不可用”，未在本机实测；短信 / 密码登录不走这些函数）。
旧代码在已执行 017 的库上不受影响（没有人调用新函数）。

```bash
for f in 017_qr_login 018_member_stop_sessions; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
```

执行后核对（以 `huahai_owner`）：

```sql
SELECT to_regclass('iam.qr_login_challenges') IS NOT NULL;                    -- 期望 t
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('admin_rpc.qr_login_create(text,text)'),
  to_regprocedure('admin_rpc.qr_login_poll(uuid,text)'),
  to_regprocedure('admin_rpc.qr_login_consume(uuid,text,uuid)'),
  to_regprocedure('admin_rpc.qr_login_refuse(uuid,text)'),
  to_regprocedure('farm.qr_login_scan(text)'),
  to_regprocedure('farm.qr_login_confirm(text)'),
  to_regprocedure('farm.qr_login_cancel(text)'));                              -- 期望 7
```

回退：先回代码（API、admin-web 切回第三期 release；小程序旧版没有扫码页，不受影响），再**按 018 → 017 的顺序**：

```bash
for f in 018_member_stop_sessions 017_qr_login; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/${f}_down.sql || break
done
```

017 回退删挑战表与函数：未结束的扫码挑战作废，**已签发的电脑会话不受影响**；018 回退只删触发器（已作废的会话不恢复）。只回代码不回数据库也安全；只回数据库不回代码不行。

### 10.9.3 小程序码、Nginx 与客户端地址

**二维码有两种**（后端自动选，无需开关）：
- **文本二维码**（默认，什么都不配置时）：接口返回 `HUAHAI-LOGIN:<8 位短码>`，登录页画普通二维码，小程序“我的 → 扫码登录电脑后台”里用 `wx.scanCode` 识别。**微信自带的“扫一扫”扫这种码只会显示一串文字**，必须在小程序里扫。
- **小程序码**（真正的“用微信扫一扫就打开小程序确认页”）：在**管理 API 进程**（不只是农事任务）的环境里设置 `HUAI_FARM_WECHAT_LOGIN_FILE=/etc/huahai-iot-admin/wechat-login.json`（0600、服务用户独占，内容 `{"appid":"wx…","app_secret":"…"}`，只有这两项；与 10.4 的小程序订阅消息同一份文件，已有则不用新建）。
  后端用它调用微信 `getwxacodeunlimit`（`page=pages/qrLogin/index`、`scene=短码`、`env_version=release`，`check_path=false`）。生成失败或配置无效时自动回落文本二维码，日志里只有一行警告，不含凭据。
  - **小程序必须已有一个已发布（线上）版本且包含 `pages/qrLogin/index` 页面**：`env_version=release` 生成的码只能打开线上版本；版本没发布、页面不在线上版时，扫码会打不开或提示页面不存在。发布前后端用文本二维码即可。
  - 微信公众平台里把服务器出口 IP 加入“IP 白名单”（获取 access_token 需要）；服务器如走受控出口，设置 `HUAI_CONTROLLED_HTTPS_PROXY_URL`（私网地址，目标仅 `api.weixin.qq.com`，与 10.4 相同）。
  - 可选：微信公众平台“开发管理 → 开发设置 → 扫普通链接二维码打开小程序”不是本期必需（本期用的是小程序码，不是普通链接二维码）。

**Nginx**：管理后台 2 条、农事 3 条（已写进 `deploy/nginx-admin-route-map.conf.example`、`deploy/farm/nginx-farm-route-map.conf.example`），同步到两台现网的 map 并 `nginx -t && nginx -s reload`：
- 管理后台：`POST /auth/qr/challenges`、`GET /auth/qr/challenges/{challenge_id}`（匿名，不需要会话；后端按客户端地址限流）。
- 农事：`POST /me/qr-login/{短码 8 位}/scan`、`/confirm`、`/cancel`（小程序会话）。

**转发真实客户端地址**：创建二维码按“客户端地址”限流（每地址每分钟 ≤ 20 次，之后 429）。后端取的是 uvicorn 解析后的 `request.client.host`（uvicorn 默认只信任来自本机 127.0.0.1 的代理给的 `X-Forwarded-For`（`deploy/huahai-iot-admin.service.example` 没有改这个默认），不信任请求自报的转发头）。
所以两台 Nginx 的 `location` 都要保持 `proxy_set_header X-Forwarded-For $remote_addr;`（现有 vhost 示例已是；中继那台透传边缘设的值）。如果漏了，所有用户在后端看来是同一个地址，全站每分钟只能刷新 20 次二维码，办公室里几个人同时刷新就会互相 429。

### 10.9.4 小程序

小程序要随同发布包含 `pages/qrLogin/index`、“我的 → 扫码登录电脑后台”和绑定手机号页“点输入框一键填入微信昵称”。旧版小程序在新后端上照常可用（只是没有扫码入口）。
昵称一键填入（`type="nickname"` 输入框）本机没有真机验证，发布前在真机 / 开发者工具里确认弹出昵称建议。

## 10.10 用户系统简化第四期：场长管本基地的人（2026-11-24，已上线 2026-11-24）

内容：场长在本基地添加人员（按手机号判定新人 / 同一个人 / 已在本公司 / 已停用可恢复 / “是另一个人”拿回号码）、改职责和塘、停用、解除微信绑定；
加入申请选基地，由该基地场长批准；本人在小程序换手机号（电脑登录手机号同步）；电脑与小程序人员页、待批准数。迁移 019。
设计 `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §5.6 / §5.8 / §5.9，计划 `docs/plans/USER_SYSTEM_PHASE4_PLAN_20261124.md`，
本机验收 `docs/plans/USER_SYSTEM_PHASE4_ACCEPTANCE_20261124.md`（8 / 8 条走查通过；验收发现的 F1 让号后恢复的人电脑登录被拒、F4 人员页先请求平台专属职责定义已在平台 `claude/user-system-simplify` 968810b 修掉，F3 小程序手机号带 +86 已在小程序 47ff66c 修掉）。
分支：平台 `claude/user-system-simplify`；小程序 `claude/mini-user-system-p1`（发布哪个版本由用户定）。本节接在 10.8、10.9 之后：010–018 必须已执行。

### 10.10.1 前提与上线前只读检查

- **手机号摘要密钥两边必须同一把**（验收 F5）：小程序换手机号（`POST /me/phone/change`）在**农事侧**用 `huahai_iot_farm.phone_binding` 读到的
  `HUAHAI_PHONE_CONFIG_FILE` 里的 `hmac_secret_base64` 算新号摘要，电脑短信登录在**后台侧**用 `huahai_iot_admin.phone_runtime` 读同一个变量算摘要。
  现网农事路由与后台路由在同一个 `huahai-iot-admin` 进程里（农事环境由 drop-in `huahai-iot-admin-farm.conf` 追加 `farm-api.env`），
  正常就是同一个文件；切代码前确认 `farm-api.env` **没有**另设一个不同路径的 `HUAHAI_PHONE_CONFIG_FILE`，任何另起的、加载农事路由的进程也指向同一个文件。
  两边不一致的后果：本人换号后，电脑上用新号短信登录被拒（`PHONE_NOT_AUTHORIZED`），数据本身不坏。
- 先执行 10.7.1 的前提（短信配置有效、验证器开关两处一致）。
- 部署前在生产库**只读**跑下面的核对，结果记入部署记录（以 `huahai_owner` 执行：表都是 FORCE RLS）：

```sql
BEGIN READ ONLY;
-- (a) 019 依赖的前几期函数都在（010 / 011 / 012 / 015）：期望 5
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('iam.mfa_required()'),
  to_regprocedure('farm.claim_person_by_phone(text)'),
  to_regprocedure('farm.phone_claim_outcome(text)'),
  to_regprocedure('iam.is_member_shadow_account(uuid)'),
  to_regprocedure('admin_rpc.ensure_member_shadow_account(text,text,text)'));

-- (b) 019 是否已执行过（首次部署期望 f；重复执行无害，只为记录）
SELECT EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'farm' AND table_name = 'company_join_requests' AND column_name = 'station_id');

-- (c) 待处理的加入申请：019 之前的申请没有基地，执行后只有公司超级管理员能批（场长看不到），过目
SELECT org.name AS company, count(*) AS pending
FROM farm.company_join_requests j JOIN iot.organizations org USING (organization_id)
WHERE j.status = 'PENDING' GROUP BY org.name ORDER BY org.name;

-- (d) 在所有公司都已停用、手机号还在的人：019 起他们不再占用手机号（用户决定，设计 §12-15），
--     别人添加或认领这个号时号码会让给新的人（旧人的微信绑定、小程序会话、电脑登录随之清掉），过目
SELECT b.user_id AS person_id, b.display_name,
       pg_catalog.left(pg_catalog.right(b.phone, 11), 3) || '****' || pg_catalog.right(b.phone, 4) AS phone_masked,
       b.linked_admin_user_id IS NOT NULL AS has_backend_account,
       EXISTS (SELECT 1 FROM farm.wechat_identities w WHERE w.user_id = b.user_id) AS has_wechat
FROM farm.business_users b
WHERE b.phone IS NOT NULL AND b.status = 'ACTIVE'
  AND EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = b.user_id)
  AND NOT EXISTS (SELECT 1 FROM farm.company_memberships m WHERE m.user_id = b.user_id AND m.status = 'ACTIVE')
ORDER BY b.display_name;

-- (e) 同时在多家公司在用、绑着微信的人：019 起只有平台超管能解除他们的微信绑定（用户决定 5），过目
SELECT b.display_name, string_agg(org.name, '；' ORDER BY org.name) AS active_companies
FROM farm.business_users b
JOIN farm.wechat_identities w ON w.user_id = b.user_id
JOIN farm.company_memberships m ON m.user_id = b.user_id AND m.status = 'ACTIVE'
JOIN iot.organizations org ON org.organization_id = m.organization_id
GROUP BY b.user_id, b.display_name HAVING count(DISTINCT m.organization_id) > 1
ORDER BY b.display_name;
ROLLBACK;
```

（本机已在测试库上执行过这组语句，确认语法与列名；生产结果须现场跑。）

### 10.10.2 顺序

**…→ 018 → 019 → 切代码（API、admin-web）→ 小程序发布**。019 只加或放宽、可重复执行（重复执行只出 NOTICE）。
**新代码依赖 019 的函数，不能先切代码。** 019 用 `CREATE OR REPLACE` 改了 `farm.phone_claim_outcome` / `farm.claim_person_by_phone`
（新增 RETIRE：号码旧主人已全部停用时让号）与 `admin_rpc.phone_identity('change_phone')`，旧代码调用它们时行为随之改变
（本机没有用旧代码在 019 库上逐条实测），所以和 012 一样 **019 紧挨着切代码执行**。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/019_member_management.sql
```

执行后核对（以 `huahai_owner`）：

```sql
SELECT EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema = 'farm' AND table_name = 'company_join_requests' AND column_name = 'station_id');  -- 期望 t
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('farm.public_join_stations(uuid)'),
  to_regprocedure('farm.join_request_station_name(uuid)'),
  to_regprocedure('farm.member_phone_check(text)'),
  to_regprocedure('farm.add_member_by_phone(text,text,text,text,text)'),
  to_regprocedure('farm.restore_member_phone(uuid,text)'),
  to_regprocedure('farm.unbind_member_wechat(uuid)'),
  to_regprocedure('farm.company_member_identity_flags()'),
  to_regprocedure('farm.change_own_phone(text,text)'),
  to_regprocedure('farm.release_person_phone(uuid,uuid,text)'),
  to_regprocedure('admin_rpc.release_shadow_phone(uuid)'),
  to_regprocedure('admin_rpc.sync_shadow_phone(uuid,text)'),
  to_regprocedure('farm.sync_shadow_display_name(uuid)'),
  to_regprocedure('admin_rpc.sync_shadow_display_name(uuid,text)'));         -- 期望 13
SELECT pg_get_constraintdef(oid) LIKE '%RETIRE%UNBIND%'
FROM pg_constraint WHERE conname = 'person_claim_events_outcome_check';     -- 期望 t
```

切代码：API（含 farm 路由，同一进程）与 admin-web 静态资源一起切。小程序：API 切好后再发；旧版小程序在新后端上照常可用
（申请加入不带基地时只到公司超级管理员；旧版没有“添加人员”“换手机号”入口）。

### 10.10.3 Nginx

农事 7 条（`$huahai_farm_route_allowed`，已写进 `deploy/farm/nginx-farm-route-map.conf.example`；电脑人员页也走这些农事路由），
同步到两台现网的 map 并 `nginx -t && nginx -s reload`（`{uuid}` 段用示例里的 UUID 正则）：

- `GET /api/iot/farm/v1/organizations/{uuid}/me/member-authority`
- `POST /api/iot/farm/v1/organizations/{uuid}/members`、`POST …/members/phone-check`
- `PUT /api/iot/farm/v1/organizations/{uuid}/members/{uuid}/assignment`、`POST …/members/{uuid}/wechat-unbind`、`PATCH …/members/{uuid}/name-phone`（027，改姓名 / 改没登录过的人的手机号）
- `POST /api/iot/farm/v1/me/phone/change`（小程序会话）
- `GET /api/iot/farm/v1/companies/{uuid}/join-stations`（申请加入时选基地；未入公司的小程序会话也要能访问）

管理后台侧本期没有新路由（电脑上本人换号用的 `POST /api/iot/admin/v1/auth/phone/change` 早已在 `deploy/nginx-admin-route-map.conf.example`，部署前确认现网 map 里有）。
10.7.3 提到的 `GET /me/phone`、`POST /me/phone/codes`、`POST /me/phone` 现网已放行，仓库示例 2026-12-17 已补上。

### 10.10.4 回退

先回代码（API、admin-web 切回第二 / 三期 release；小程序新版对旧后端会拿不到 `member-authority` 等接口，回退后端时小程序也要回到上一版），再执行：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/019_member_management_down.sql
```

若第五期（020）也已执行，先按 10.11.4 回退 020，再回 019（与执行顺序相反；020 不依赖 019，但按序回退最稳妥）。

- 019 回退恢复 012 版认领判定 / 执行与 010 版 `admin_rpc.phone_identity`，删本迁移新增的函数、申请的基地列（连同外键与索引），收回补充授权；
  认领记录的结果检查收窄回 CLAIM / REBIND / MERGE（`NOT VALID`，已写的 RETIRE / UNBIND 行保留）。
- **不回退已发生的数据**：已添加 / 恢复的人员与成员关系、清掉的号码与微信绑定、换过的手机号与电脑登录名都保留；
  **让号时清掉的 `farm.business_users.linked_admin_user_id` 不恢复**（旧电脑账号登录名已是 `released_…`、不能登录；原关联只留在 RETIRE 记录的 `moved_admin_user_id` 里，需要时人工查）；
  加入申请上已选的基地随列删除（申请本身保留，回退后只有公司超级管理员能批）。
- 只回代码不回数据库：旧代码会遇到 019 改过的认领 / 换号判定（见 10.10.2），可用但行为按新规则；只回数据库不回代码不行（新代码依赖 019）。

## 10.11 用户系统简化第五期：登录记录、退出其他电脑、旧页面下线（2026-11-24，已上线 2026-11-24）

内容：电脑每次登录（扫码 / 短信 / 密码）记一条登录记录，新电脑用短信或密码登录时小程序“我的”出红点；电脑“我的账号”（姓名、手机号、登录密码、最近登录记录、退出其他电脑）；
小程序“登录记录”“退出全部电脑”“设置电脑登录密码”；删除旧版账号管理页面与旧接口（“人员高级设置”“后台登录账号”“手机号邀请”“任命最高负责人”“纳入现有后台员工”、
小程序“平台管理 → 人员与权限”换成新人员页）；菜单按最终形态。迁移 020。
设计 `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §5.7 / §6.6 / §7.2–§7.4，计划 `docs/plans/USER_SYSTEM_PHASE5_PLAN_20261124.md`，
本机验收 `docs/plans/USER_SYSTEM_PHASE5_ACCEPTANCE_20261124.md`（8 / 8 条走查通过；F2 / F3 / F4 / F6 已在 `claude/p5-integration` 修掉，F1 / F5 见 10.11.5）。
分支：平台 `claude/p5-integration`（第五期合并 + 第四期修复合入）；小程序 `claude/mini-user-system-p1`。本节接在 10.10 之后。

### 10.11.1 前提与上线前只读检查

- **设备 Cookie**：登录成功时后端发一个设备标记 Cookie（只存它的摘要，用来判断“新电脑”）。安全模式（`cookie_secure=true`，生产）下名字是
  **`__Host-huai_dev`**：`Secure; HttpOnly; Path=/; SameSite=Lax`、不带 `Domain`、有效期 1 年。`__Host-` 前缀要求整站 HTTPS 且不能带 `Domain`——
  Nginx 不要改写或剥掉这个 `Set-Cookie`，也不要给它加 `Domain`，否则浏览器拒收，每次登录都会被当成“新电脑”。本机是非安全模式（名字 `huai_dev`），`__Host-` 这条没有实测。
- **客户端地址**：登录记录里的 IP 取 uvicorn 解析后的 `request.client.host`（不读请求自报的转发头）。uvicorn 默认开着 `--proxy-headers`、
  只信任来自 `127.0.0.1` 的代理（`--forwarded-allow-ips` / `FORWARDED_ALLOW_IPS` 默认值；`deploy/huahai-iot-admin.service.example` 没改这个默认）。
  所以：两台 Nginx 的 `location` 都要保持 `proxy_set_header X-Forwarded-For $remote_addr;`（中继那台透传边缘设的值，同 10.9.3）；
  Nginx 不是从 `127.0.0.1` 连 uvicorn 时，要把 Nginx 的地址加进 `--forwarded-allow-ips`。**漏了的后果**：所有登录记录的 IP 都是代理地址（显示成 `127.0.*.*` 之类），
  看不出是哪里登录的（10.9.3 的扫码限流也会变成全站共用一个地址）。上线后用一台外网电脑登录一次，看“我的账号”里的 IP 是否是它的公网地址（遮掩后两段）。
- 浏览器原文不入库，只存解析结果（如 `Chrome · Windows`）；记录保留 90 天，写入时顺手删过期的。
- 部署前**只读**核对（以 `huahai_owner`）：

```sql
BEGIN READ ONLY;
-- (a) 020 依赖的函数（015 / 017）都在：期望 3
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('iam.is_member_shadow_account(uuid)'),
  to_regprocedure('admin_rpc.sync_member_shadow_scope(uuid,uuid,boolean)'),
  to_regprocedure('iam.qr_login_person_allowed(uuid)'));
-- (b) 020 是否已执行过（首次部署期望 f）
SELECT to_regclass('iam.admin_login_records') IS NOT NULL;
-- (c) 当前有效的电脑会话数（020 之前签发的会话没有登录记录，“我的账号”里看不到它们，但“退出其他电脑”照样会退出它们）
SELECT count(*) FROM iam.admin_sessions s WHERE s.revoked_at IS NULL AND s.absolute_expires_at > now();
ROLLBACK;
```

### 10.11.2 顺序

**…→ 019 → 020 → 切代码（API、admin-web）→ 小程序发布**。020 只新增对象（一张表 + 若干函数）、可重复执行；旧代码不调用这些函数，所以 020 可以先于切代码执行。
**新代码依赖 020**：没有 020 时登录本身不受影响（写登录记录失败只记一行日志），但“我的账号”的手机号行读不到、登录记录 / 退出其他电脑 / 小程序设密码都会报错，所以不能先切代码。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/020_login_records.sql
```

执行后核对（以 `huahai_owner`）：

```sql
SELECT to_regclass('iam.admin_login_records') IS NOT NULL;                   -- 期望 t
SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
WHERE oid = 'iam.admin_login_records'::regclass;                             -- 期望 t
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('admin_rpc.login_record_create(text,text,text,inet,text)'),
  to_regprocedure('admin_rpc.my_login_records(text)'),
  to_regprocedure('admin_rpc.revoke_my_other_sessions(text)'),
  to_regprocedure('admin_rpc.my_phone_masked(text)'),
  to_regprocedure('farm.my_login_alert_count()'),
  to_regprocedure('farm.my_login_records()'),
  to_regprocedure('farm.sign_out_my_computers()'),
  to_regprocedure('farm.set_my_computer_password(text,text)'));             -- 期望 8
SELECT has_table_privilege('huahai_admin_login', 'iam.admin_login_records', 'SELECT'),
       has_table_privilege('huahai_farm_runtime', 'iam.admin_login_records', 'SELECT');  -- 期望 f, f（只能经函数读写）
```

切代码：API 与 admin-web 一起切（admin-web 已删除旧页面与旧入口，旧地址 `?workspace=permissions|identity|users|onboarding` 落到运营总览）。
小程序：API 切好后再发（新版有“登录记录”“退出全部电脑”“设置电脑登录密码”与红点；旧版在新后端上照常可用，只是没有这些入口，旧“平台管理 → 人员与权限”两页调用的旧接口已删，旧版里这两页会报错）。

### 10.11.3 Nginx

**新增**（已写进示例），同步到两台现网的 map 并 `nginx -t && nginx -s reload`：

- 管理后台（`deploy/nginx-admin-route-map.conf.example`）：`GET /api/iot/admin/v1/me/logins`、`POST /api/iot/admin/v1/auth/sessions/revoke-others`。
- 农事（`deploy/farm/nginx-farm-route-map.conf.example`，小程序会话）：`GET /api/iot/farm/v1/me/logins`、`POST /api/iot/farm/v1/me/computers/sign-out`、`POST /api/iot/farm/v1/me/password`。

**删除**：以下接口已从后端删掉（6373fc5、b666d87），请求会得到 404 / 405；从两台现网 map 里去掉对应行，免得白名单里留着不存在的入口：

| map | 去掉的行（`{id}` 为 `[A-Za-z0-9_.:-]{1,128}`，`{uuid}` 为 UUID 正则） |
|---|---|
| `$huahai_admin_route_allowed` | `POST /api/iot/admin/v1/users`、`POST …/users/onboard`、`POST …/users/phone-invitations`、`GET` 与 `PATCH …/users/{id}`、`POST …/users/{id}/revoke-sessions`、`POST …/users/{id}/roles` |
| `$huahai_farm_admin_route_allowed`（农事整合入口） | `GET /api/iot/admin/v1/organizations/{uuid}/permission-owners`、`PUT …/permission-owners/{uuid}`、`GET /api/iot/admin/v1/function-permissions`、`GET …/organizations/{uuid}/function-users`、`GET` 与 `PUT …/organizations/{uuid}/users/{uuid}/function-permissions`（旧“人员高级设置”的按人功能授权，已删除） |
| `$huahai_farm_route_allowed` | `POST /api/iot/farm/v1/organizations/{uuid}/members/from-admin` |

同批删掉、但仓库示例里本来就没有的接口（现网 map 里若有也一并去掉）：`POST /api/iot/admin/v1/users/{id}/access-changes`、`GET …/users/{id}/command-results/{kind}`、
农事 `GET` 与 `PUT /api/iot/farm/v1/organizations/{uuid}/members/{uuid}/company-owner`。
保留的 `GET /api/iot/admin/v1/users`、`/me`、`/organizations` 照旧放行。

### 10.11.4 回退

先回代码（API、admin-web 切回第四期 release；**旧页面会随旧代码回来**），再执行：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/020_login_records_down.sql
```

- 020 回退删登录记录相关函数与 `iam.admin_login_records`（**登录记录随表删除**）；已被“退出其他电脑”退出的会话不恢复；
  小程序“设置电脑登录密码”时建的成员影子账号与已设的密码保留（同 015 回退不删已建的影子账号）。
- 回代码时，把 10.11.3 删掉的 Nginx 行加回、新增的行可留可删（旧代码没有这些路由，Nginx 放行后后端回 404）。
- 只回代码不回数据库也安全（旧代码不调用 020 的函数；设备 Cookie 留在浏览器里无害）；只回数据库不回代码不行（见 10.11.2）。

### 10.11.5 未尽事项

- ~~验收 F1~~ 已解决（2026-11-24 用户决定删除）：`GET|PUT /api/iot/admin/v1/organizations/{uuid}/users/{uuid}/function-permissions`
  已从后端删除（请求得到 404），示例 map 已去掉这两行，现网 map 按 10.11.3 一并去掉。数据库函数
  `admin_rpc.get_function_permissions` / `set_function_permissions` 与 `iam.function_permission_sets` 保留不动（无迁移）：
  前者仍供权限计算读取，生产启动检查仍要求两者存在；已有的按人授权行照旧生效，但除停用成员时的清空外，已没有入口再写按人授权（含“只大屏”使用面）。
- 验收 F5：390 宽时电脑人员页表格需横向滚动，未改。
- 没有验证的：真实微信与真机小程序、真实短信、`__Host-huai_dev`（安全模式）、真实公网 IP 遮掩显示、多台电脑并发。上线后按 10.11.1 用外网电脑各登录一次核对。

## 10.12 用户系统简化第六期：只看大屏（2026-11-24，已上线 2026-11-24）

内容：第 8 个职责“只看大屏”（`SCREEN_VIEWER`，给具体的人：手机号登录电脑后只能进大屏，进不了后台；范围只能全公司或整个基地；职责设置里锁定、不能做个人调整；
小程序工作台只显示说明卡和“扫码登录电脑后台”）；办公室大屏幕账号（没有手机号，用建的人设的账号密码登录，只能进大屏、只看所选基地；
电脑后台“人员 → 大屏幕”标签里由公司超级管理员和场长管理，场长只能管本基地的）。迁移 021、022、023
（023 是验收 F1 的修复：大屏幕账号没有业务身份，原来读不到本基地塘口；见 `docs/plans/USER_SYSTEM_PHASE6_ACCEPTANCE_20261124.md`）。
设计 `docs/plans/USER_SYSTEM_SIMPLIFICATION_20261123.md` §11（26–29），计划 `docs/plans/USER_SYSTEM_PHASE6_PLAN_20261124.md`。
分支：平台 `claude/p6-integration`（第六期合并）；小程序 `claude/mini-user-system-p1`（第六期提交 dfaa57b、8e9621c；发布哪个版本由用户定）。
本节接在 10.11 之后：010–020 必须已执行。整条顺序见 §10.6.1。

### 10.12.1 前提与上线前只读检查

- 没有新的配置项与环境变量。大屏幕账号的密码摘要由 API 进程用现有的 Argon2id（`hash_admin_password`）算好再交给数据库。
- 大屏幕账号与普通电脑会话一样：空闲 15 分钟、最长 8 小时；大屏轮询会刷新空闲计时，**每 8 小时要在屏幕上重新登录一次**（用户决定，§11-29），上线时告知使用方。
- 部署前**只读**核对（以 `huahai_owner`）：

```sql
BEGIN READ ONLY;
-- (a) 021 / 022 依赖的前几期对象都在（013 / 015 / 019 / 020）：期望 5, t
SELECT (SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('farm.role_allows_backend(text,text)'),
  to_regprocedure('iam.farm_member_permission(uuid,uuid,text)'),
  to_regprocedure('farm.add_member_by_phone(text,text,text,text,text)'),
  to_regprocedure('farm.current_actor_is_platform_super_admin()'),
  to_regprocedure('iam.login_record_revoke_sessions(uuid,uuid,text)'))) AS functions,
       to_regclass('iam.admin_login_records') IS NOT NULL AS login_records;

-- (b) 021 / 022 / 023 是否已执行过（首次部署期望 f, f, f；重复执行无害，只为记录）
SELECT EXISTS (SELECT 1 FROM farm.role_definitions WHERE role_code = 'SCREEN_VIEWER') AS has_021,
       to_regclass('iam.screen_accounts') IS NOT NULL AS has_022,
       to_regprocedure('farm.current_screen_account_stations()') IS NOT NULL AS has_023;

-- (c) 后台 VIEWER 角色在用：期望 1（没有时新建大屏幕账号返回 503“暂时不能建大屏幕账号”）
SELECT count(*) FROM iam.roles WHERE role_code = 'VIEWER' AND status = 'ACTIVE';

-- (d) 现有的“只大屏”电脑账号（旧“人员高级设置”里设的）：照旧能登录，但不会出现在新的“大屏幕”标签里，也没有页面再管它们，过目
SELECT org.name AS company, u.login_name, u.display_name, u.status
FROM iam.function_permission_sets f
JOIN iam.admin_users u USING (user_id)
JOIN iot.organizations org USING (organization_id)
WHERE f.surface_mode = 'SCREEN_ONLY'
ORDER BY org.name, u.login_name;
ROLLBACK;
```

（本机已在测试库上执行过这组语句，确认语法与列名；生产结果须现场跑。(a) 在整条发布里要等 020 执行后才会对，见 §10.6.1。）

### 10.12.2 顺序

**…→ 020 → 021 → 022 → 023 → 切代码（API、admin-web）→ 小程序发布**。三个迁移都只加或放宽、可重复执行（重复执行只出 NOTICE）。
021 依赖 013 / 015 / 019；022 依赖 015 / 019 / 020，**不依赖 021**；023 依赖 022（按编号顺序执行即可）。
023 新增 `farm.current_screen_account_stations()`（当前电脑会话若是本公司在用的大屏幕账号、且没有业务身份，返回它能看的在用基地，否则空），
并用 `CREATE OR REPLACE` 给 `farm.can_read_unit` 末尾加一支“没有业务身份 + 塘所在基地在上面的范围里”（原文其余逐字不变，属主与授权保留）。
有业务身份的事务（所有现有调用）这一支恒为假，对旧代码没有影响；新函数只授 `can_read_unit` 现有的三个调用方（`huahai_farm_iot_read_owner`、`huahai_farm_runtime`、`huahai_farm_water_read_owner`）。
**新代码对大屏幕账号依赖 023**：没有 023 时大屏幕账号进大屏后塘口接口报错（会调用不存在的函数）。
**新代码依赖 021 / 022，不能先切代码**：没有 021 时安排“只看大屏”会被成员表的职责约束拒绝；没有 022 时“大屏幕”标签的四个接口报错。按代码看两者都没有启动核对，缺了进程照样起来，所以要先核对再切。
021 用 `CREATE OR REPLACE` 改了 `farm.role_allows_backend`、`iam.farm_member_permission`、`farm.add_member_by_phone`（其他职责的结果逐字不变，只多出 SCREEN_VIEWER 分支），没有人用这个职责之前对旧代码没有影响。

锁：021 给 `farm.role_definitions`、`farm.company_memberships` 换职责约束（短暂 ACCESS EXCLUSIVE，并扫一遍两张小表）；022 在 `iot.stations` 上建触发器、
给 `iot.organizations`、`iam.admin_users`、`farm.business_users` 建外键（短暂 SHARE ROW EXCLUSIVE）。都带 `lock_timeout`，拿不到锁就失败，直接重跑该脚本：

```bash
for f in 021_screen_viewer_role 022_screen_accounts 023_screen_account_pond_reads; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
```

023 只换函数（`CREATE OR REPLACE` 拿 `pg_proc` 行锁，不锁表），正在执行的读事务不受影响。

执行后核对（以 `huahai_owner`）：

```sql
SELECT count(*) FROM farm.role_definitions;                                    -- 期望 8
SELECT editable, sort, array(SELECT item_key FROM farm.role_default_items i WHERE i.role_code = d.role_code)
FROM farm.role_definitions d WHERE role_code = 'SCREEN_VIEWER';                -- 期望 f, 8, {view_screen}
SELECT farm.role_allows_backend('SCREEN_VIEWER', 'screen:read'),
       farm.role_allows_backend('SCREEN_VIEWER', 'surface.backend.access'),
       farm.role_allows_backend('OBSERVER', 'surface.backend.access');         -- 期望 t, f, t
SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
WHERE oid = 'iam.screen_accounts'::regclass;                                   -- 期望 t
SELECT count(*) FROM pg_proc WHERE oid IN (
  to_regprocedure('farm.screen_account_authority()'),
  to_regprocedure('farm.screen_accounts_list()'),
  to_regprocedure('farm.screen_account_create(text,text,text,text,uuid[])'),
  to_regprocedure('farm.screen_account_update(uuid,text,text,uuid[],text)'),
  to_regprocedure('farm.screen_account_set_password(uuid,text)'));            -- 期望 5
SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'iot.stations'::regclass
               AND tgname = 'screen_accounts_new_station');                    -- 期望 t
SELECT has_function_privilege('huahai_farm_runtime', 'farm.screen_account_create(text,text,text,text,uuid[])', 'EXECUTE'),
       has_function_privilege('public', 'farm.screen_account_create(text,text,text,text,uuid[])', 'EXECUTE'),
       has_table_privilege('huahai_farm_runtime', 'iam.screen_accounts', 'SELECT');  -- 期望 t, f, f（只能经函数读写）
SELECT has_function_privilege('huahai_farm_iot_read_owner', 'farm.current_screen_account_stations()', 'EXECUTE'),
       has_function_privilege('huahai_farm_runtime', 'farm.current_screen_account_stations()', 'EXECUTE'),
       has_function_privilege('public', 'farm.current_screen_account_stations()', 'EXECUTE');  -- 期望 t, t, f
SELECT pg_get_functiondef('farm.can_read_unit(uuid)'::regprocedure) LIKE '%current_screen_account_stations%'; -- 期望 t
```

（本机已在执行过 001–023 的测试库上跑过这组核对，结果与期望一致。）

切代码：API（含 farm 路由，同一进程）与 admin-web 静态资源一起切。小程序：API 切好后再发；旧版小程序在新后端上照常可用
（职责清单从服务端读，会多出“只看大屏”；旧版没有给只看大屏的人的说明卡，这些人请用新版，后台权限由服务端照样限制）。

上线后核对：公司超级管理员在“人员 → 大屏幕”建一个账号（选一个基地）→ 在另一台电脑用这个账号密码登录 → 直接进这个基地的大屏、看到本基地的塘口列表（023）、打不开后台页面；
在列表里停用它 → 那台电脑下次刷新回到登录页；再恢复、重设密码（同样退出）。

### 10.12.3 Nginx

农事 4 条（`$huahai_farm_route_allowed`，已写进 `deploy/farm/nginx-farm-route-map.conf.example`；电脑后台“大屏幕”标签经现有 admin 代理走这些农事路由），
同步到两台现网的 map 并 `nginx -t && nginx -s reload`（`{uuid}` 段用示例里的 UUID 正则）：

- `GET /api/iot/farm/v1/organizations/{uuid}/screen-accounts`
- `POST /api/iot/farm/v1/organizations/{uuid}/screen-accounts`
- `PATCH /api/iot/farm/v1/organizations/{uuid}/screen-accounts/{uuid}`
- `POST /api/iot/farm/v1/organizations/{uuid}/screen-accounts/{uuid}/password`

管理后台侧没有新路由：大屏幕账号用现有的 `POST /api/iot/admin/v1/auth/login` 登录，进大屏走现有大屏路由；“只看大屏”的职责走现有的 `role-definitions` 与人员路由（10.8.3、10.10.3）。

### 10.12.4 回退

先回代码（API、admin-web 切回第五期 release；小程序新版对旧后端只是多一个旧后端不认识的职责，回退后端时小程序一并回到上一版），再**按 023 → 022 → 021 的顺序**：

```bash
for f in 023_screen_account_pond_reads 022_screen_accounts 021_screen_viewer_role; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/${f}_down.sql || break
done
```

- **023 必须先于 022 回退**：023 的新函数读 `iam.screen_accounts`，先删了表再调 `can_read_unit` 会报错。023 回退把 `farm.can_read_unit` 还原为线上原文、删
  `farm.current_screen_account_stations()`，不动数据；只回退 023（不回 022）时，大屏幕账号能登录、进大屏，但塘口接口回到 403（只回代码不回 023 无影响：旧代码不调新函数，这一支对有业务身份的事务恒为假）。
- **022 回退会停用全部大屏幕账号**：先退出它们的全部电脑会话、把对应电脑账号设为 `DISABLED`，再删函数、触发器与 `iam.screen_accounts` 表（名称、谁建的随表删除），收回补充授权。
  电脑账号本身与角色 / 范围历史按 015 / 020 回退的惯例保留不删；回退后没有页面能管它们，所以不能让它们继续登录。重新执行 022 不会自动恢复这些账号（表是空的），需要时在“大屏幕”标签重新建。
- **021 回退会被拒绝**（`SCREEN_VIEWER_ROLLBACK_BLOCKED`）如果有成员关系（含已停用的）用着“只看大屏”：先由人决定这些人改成哪个职责并改好，再回退；回退里不会悄悄改人。
  回退原样恢复三个函数（013 / 015 / 019 原文），删职责行与默认项，职责约束回到 7 个职责。
- 只回代码不回数据库：旧代码不调用 022 的函数，但**已建的大屏幕账号照样能用账号密码登录、只能进大屏**（它们是普通的只大屏电脑账号），只是没有页面管理；要让它们停下就执行 022 回退。
  “只看大屏”的成员在旧代码下没有本机实测。只回数据库不回代码不行（新代码依赖 021 / 022）。

## 10.13 探头型号可读名（2026-11-24）

工作台读数卡片与设备中心里探头的型号原来直接显示 `template_id`（线上多数是 UUID）。新增只读函数按 template_id 取已发布模板
**最新版本**的 `model_name`，显示前去掉“使用说明书”和结尾的“(数字)”。

- `sql/baseline/next/025_farm_sensor_template_model_names.sql`：新建 `farm.sensor_template_model_names(text[])`
  （SECURITY DEFINER，属主 `huahai_farm_iot_read_owner`，只给 `huahai_farm_runtime` 执行，要求有公司上下文，但不按公司过滤：模板目录是平台共享的已发布数据，模板归平台组织）。
  不改表、不动数据，可重复执行，不取表锁。属主对 `iot.sensor_template_versions` 的 SELECT 与只读策略由 065 已授予，无需新增授权。

**顺序：010 → 切代码。** 新代码启动核对缺 `farm.sensor_template_model_names(text[])` 即失败（`FARM_IOT_READ_CONTRACT_REQUIRED`），
影响面同 §10.6（`huahai-iot-admin` 主进程与全部 farm worker）。现行 release 与 024 兼容，迁移可先于切代码执行。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/025_farm_sensor_template_model_names.sql
```

执行后核对（以 huahai_owner），期望 `huahai_farm_iot_read_owner, t, t, f`：

```sql
SELECT r.rolname, p.prosecdef,
       has_function_privilege('huahai_farm_runtime', p.oid, 'EXECUTE') AS runtime_exec,
       has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec
FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
WHERE p.oid = to_regprocedure('farm.sensor_template_model_names(text[])');
```

回退：先把 `huahai-iot-admin` 与全部 farm worker 切回不依赖 024 的 release 并确认已在旧 release 上运行，再执行
`sql/baseline/next/rollback/025_farm_sensor_template_model_names_down.sql`（只删这个函数）。**绝不能先跑 down。**

## 10.14 盒子拆回 / 报废（2026-11-24，已上线 2026-11-24）

设备中心盒子行“更多”里加“拆回”（离开塘，以后可以“装到塘”）和“报废”（永久不用，同时停用盒子）。两者都让盒子连同探头离开所在塘，
之前的数据、报表、历史全部保留；权限与换塘相同（`collection.deploy`），不需要第二人审批。设计：`docs/superpowers/specs/2026-11-24-box-retire-design.md`。

- `sql/baseline/next/026_farm_gateway_retire.sql`（回退 `rollback/026_farm_gateway_retire_down.sql`）：
  1. `farm.collection_changes` 的 `change_kind` 约束加 `RETIRE`（只放宽；`NOT VALID` 后 `VALIDATE`，表锁很短）；
  2. 新触发器 `history_collection_retire_dirty` + 函数 `farm._history_collection_retire_dirty()`（属主 `huahai_farm_iot_read_owner`）：
     RETIRE 后把该盒子从拆回时刻（只有登记计划的盒子从封口部署期起点）到末端交给历史索引重算；已登记的 `_history_collection_dirty()` 不动；
  3. 报废隔离分两段定义者函数，**不新增任何表授权**：
     `iot.quarantine_scrapped_gateway(uuid,uuid)`（属主 `huahai_admin_rpc_owner`，只做 `WHERE gateway_id=$1 AND auth_status='ACTIVE'` 改 `QUARANTINED`，改了返回 t，否则 f；
     只授予 `huahai_farm_iot_read_owner`）与 `farm.collection_scrap_gateway(uuid,uuid)`（属主 `huahai_farm_iot_read_owner`，
     核对“本公司、本事务刚写入、该盒子的 RETIRE/SCRAPPED 变更”后才调用前者；只授予 `huahai_farm_runtime`）。两个函数都 `SET search_path = pg_catalog`、`REVOKE ... FROM PUBLIC`。
  迁移开头核对两个属主都是 NOLOGIN、非超级用户、没有成员，不满足即中止；结尾核对新对象都不在 `farm.history_projection_contract` 里，
  且迁移前 `farm._history_contract_ok()` 为 t 时迁移后仍为 t。**不改任何已登记的函数 / 触发器 / 表权限，不需要 024 式重新批准。**
  不改表结构、不回填数据，可重复执行。
- **顺序：026 → 切代码。** 新代码启动核对缺 `farm.collection_scrap_gateway(uuid,uuid)` 即失败（`FARM_IOT_READ_CONTRACT_REQUIRED`），
  影响面同 §10.6（`huahai-iot-admin` 主进程与全部 farm worker）。现行 release 与 026 兼容（只多一种变更类型、一个触发器、两个函数），迁移可先于切代码执行。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/026_farm_gateway_retire.sql
```

执行后核对（以 huahai_owner）：

```sql
SELECT farm._history_contract_ok();                                            -- 期望 t
SELECT p.oid::regprocedure, r.rolname, r.rolcanlogin,
       EXISTS(SELECT 1 FROM pg_auth_members m WHERE m.roleid = r.oid) AS has_members,
       has_function_privilege('public', p.oid, 'EXECUTE') AS public_exec,
       has_function_privilege('huahai_farm_runtime', p.oid, 'EXECUTE') AS runtime_exec
FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
WHERE p.oid IN (to_regprocedure('farm.collection_scrap_gateway(uuid,uuid)'),
                to_regprocedure('iot.quarantine_scrapped_gateway(uuid,uuid)'));
-- 期望两行：farm.collection_scrap_gateway | huahai_farm_iot_read_owner | f | f | f | t
--          iot.quarantine_scrapped_gateway | huahai_admin_rpc_owner     | f | f | f | f
SELECT count(*) FROM farm.history_projection_contract WHERE signature IN
  ('farm.collection_scrap_gateway(uuid,uuid)', 'iot.quarantine_scrapped_gateway(uuid,uuid)');  -- 期望 0
```

切代码后核对：**`huahai-history-indexer` 仍在运行**（`systemctl is-active` / 日志里没有 `CONTRACT_MISMATCH`），`SELECT farm._history_contract_ok()` 仍为 t。

Nginx：农事 2 条（已写进 `deploy/farm/nginx-farm-route-map.conf.example`），同步到两台现网的 map 并 `nginx -t && nginx -s reload`：

- `POST /api/iot/farm/v1/organizations/{uuid}/collection/gateways/{uuid}/detachments`（拆回）
- `POST /api/iot/farm/v1/organizations/{uuid}/collection/gateways/{uuid}/scraps`（报废）

`GET .../device-board?include_scrapped=true` 走现有 device-board 路由（map 用不含查询串的 `$uri`）。

上线后（经应用，不直接改库）：旧盒 365aab14（华海/永兴ED1-V2-0001，已于 2026-11-24 手工隔离）在设备中心执行一次“报废”，
时间填 **2026-11-21 14:13**（换新盒的时间），原因填“烧毁，已换 2 号盒子”。效果：测试1塘上它的登记计划封口、那条进行中的离线预警关闭、
网关已是隔离状态则跳过隔离；之后打开“显示已报废”能看到它。再抽查测试1塘工作台只剩新盒读数、该塘历史曲线里旧盒 11-13 之前的数据还在。

回退：先把 API 与全部 farm worker 切回不依赖 026 的 release，再执行 down。**库里已有 RETIRE 变更时 down 会拒绝**（那些盒子的部署期由 RETIRE 生成，
删掉类型会让记录无法解释，需由人评估）；已被报废隔离的网关认证不会自动恢复，需要时走平台“激活网关”变更申请。

**只回退代码（不回退 026）期间，对拆回 / 报废过的盒子不做任何采集登记**：不换塘 / 装到塘、不加探头（探头登记）、不做探头换盒（作为源或目标）、
不更正、不作废、不复核后改登记。原因：旧代码的时间线忽略 RETIRE，而这些操作都会按“涉及的盒子”重算部署期并抬版本——一次就会把拆回那一段接回原塘
（只有登记计划的盒子会连封口期一起丢掉，计划重新生效），盒子和探头的读数静默回到工作台和预警；旧代码也不挡已报废的盒子换塘（报废盒子的认证仍是隔离，不会再上报）。
已写入的部署期在不动它们时照常生效；旧代码下设备中心不显示“已拆回 / 已报废”。

回退后（以及回到新代码前）用下面的只读查询核对：没有重新装过的拆回 / 报废盒子，“现在”都不应归任何塘；报废的仍是 `QUARANTINED`。

```sql
WITH live AS (   -- 每条登记的逻辑头（未被更正 / 作废覆盖），去掉作废
  SELECT c.* FROM farm.collection_changes c
  WHERE c.change_kind IN ('DEPLOY', 'RETIRE') AND c.operation <> 'VOID'
    AND NOT EXISTS (SELECT 1 FROM farm.collection_changes n WHERE n.supersedes_change_id = c.change_id)
), retired AS (
  SELECT DISTINCT ON (payload->>'gateway_id') (payload->>'gateway_id')::uuid AS gateway_id,
         payload->>'disposition' AS disposition, occurred_at
  FROM live WHERE change_kind = 'RETIRE' ORDER BY payload->>'gateway_id', occurred_at DESC
)
SELECT r.gateway_id, g.display_name, r.disposition, r.occurred_at, g.auth_status,
       EXISTS (SELECT 1 FROM live d WHERE d.change_kind = 'DEPLOY' AND (d.payload->>'gateway_id')::uuid = r.gateway_id
               AND d.occurred_at > r.occurred_at) AS reinstalled,
       farm.collection_pond_assignment(r.gateway_id, now())->>'unit_id' AS unit_now
FROM retired r JOIN iot.gateways g USING (gateway_id)
ORDER BY r.occurred_at;
-- 期望：reinstalled = f 的行 unit_now 为空；disposition = SCRAPPED 的行 auth_status = QUARANTINED（或平台已有意恢复）。
-- 有不符合的行：说明回退期间有人动过这台盒子，按设计重新拆回 / 报废（新代码）或交给人核对，不要直接改库。
```

## 10.15 工作台“当前位置 + 天气”合成一张卡（2026-11-25，后端已上线 2026-11-25，小程序上线未记录）

小程序工作台去掉“基地天气”卡（含选基地），天气改按手机当前位置查，与“当前位置”合成一张卡。没有数据库迁移，不写库、不留位置历史。

- 新接口 `POST /api/iot/farm/v1/organizations/{uuid}/location/weather`，body 同 `location/address`（`latitude`/`longitude`，GCJ-02）：
  本公司成员（含平台超管进入公司、大屏幕账号）可调；每人每公司 10 秒一次（超出 429 `LOCATION_RATE_LIMITED`，与 address 各自计数）；
  天气 Key 未配置返回 `state=NOT_CONFIGURED`；外部请求结束后再核一次成员身份；返回结构同基地天气（`location_basis=CURRENT_LOCATION`）。
- address 与 weather 都先把坐标四舍五入到 3 位小数（约 100 米）再查和做缓存键；**address 结果缓存改为 6 小时**（原 5 分钟），
  用户确认（2026-11-25）：address 缓存**不分公司和用户**，同一约 100 米格子共用一条（只是公开地理信息）；腾讯返回失败（如 status 121 配额用尽）时失败结果缓存 60 秒，避免反复撞配额；缓存上限 1024 条。
  天气仍 5 分钟。基地天气 / 预报不受影响。缓存在进程内存，重启即清。
- 腾讯逆地址解析返回 `status=121`（Key 每日调用量已到上限）是控制台配额问题，代码只能少调、界面降级为“地址暂不可用”，需在腾讯位置服务控制台调整配额。

顺序：先切 API，再发小程序（新版小程序在旧后端上天气会显示“天气暂不可用”，地址照常）。

Nginx：农事 2 条（已写进 `deploy/farm/nginx-farm-route-map.conf.example`），同步到两台现网的 map 并 `nginx -t && nginx -s reload`：

- `POST /api/iot/farm/v1/organizations/{uuid}/location/weather`（新增）
- `POST /api/iot/farm/v1/organizations/{uuid}/location/address`（现网已在用，此前仓库示例漏登记；部署时确认现网 map 已有即可）

回退：API 切回上一 release 即可；新版小程序在旧后端上只是天气显示“天气暂不可用”。

## 10.16 锦鲤通道：手工水质填数（2026-11-26，已上线 2026-11-27）

锦鲤养殖场（`iot.organizations.business_type='KOI'`，见迁移 040）的鱼池可以手工填试剂读数：KH、GH、余氯、氨氮、亚硝酸盐、硝酸盐。
只作废不删除；余氯检出（大于 0）即危险，提交后回一句处置提示。水产养殖公司调这三个接口一律 409 `KOI_ONLY`，行为不变。
设计：`docs/plans/KOI_CHANNEL_DESIGN_20261125.md`；计划：`docs/plans/KOI_CHANNEL_PHASE1_PLAN_20261126.md` Task 5。

- `sql/baseline/next/041_koi_manual_readings.sql`（回退 `rollback/041_koi_manual_readings_down.sql`）：
  1. 新表 `farm.koi_manual_readings`（属主 `huahai_owner`，开并强制行级安全 `company_boundary`，同 `farm.alert_items`；
     `huahai_farm_runtime` 只有 SELECT / INSERT / UPDATE，没有 DELETE）；
  2. 权限清单新项 `koi_water`“填手工水质（锦鲤）”（农事码 `koi.water.submit`，第 2 类日常；只在平台“职责设置”和锦鲤公司的页面显示，水产养殖公司看到的清单 / 职责默认 / 个人调整 / 成员权限 / bootstrap 与改动前一致）。职责默认只在这一项第一次建立时写入：
     公司超级管理员、场长、技术员、养殖员，并把这四个职责的版本 +1；之后由平台“职责设置”维护，重复执行不覆盖；
  3. `farm.ensure_runtime_task_actor` 取 013 定义原样复制、拒绝清单末尾加 `koi.water.submit`；已有系统任务账号补这一条拒绝。
  不涉及历史投影函数指纹契约，可重复执行。
- **顺序：040 → 041 → 切代码，041 紧挨着切代码执行。** 新代码在没有 041 的库上调这三个接口会因缺表报错。
  **041 不能提前很久执行**：旧代码不按公司类型过滤权限清单，041 写入的 `koi_water` 项会出现在水产养殖公司的
  “职责与权限”（公司 `/role-definitions`、个人调整等）里，直到新代码上线。所以迁移放在切代码前一刻执行（整体顺序见 10.20.4）。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/041_koi_manual_readings.sql
```

执行后核对（以 huahai_owner）：

```sql
SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = 'farm.koi_manual_readings'::regclass;  -- 期望 t | t
SELECT has_table_privilege('huahai_farm_runtime', 'farm.koi_manual_readings', 'DELETE');               -- 期望 f
SELECT role_code FROM farm.role_default_items WHERE item_key = 'koi_water' ORDER BY 1;
-- 期望 4 行：COMPANY_ADMIN / FARMER / MANAGER / TECHNICIAN
SELECT farm.role_allows_farm('FARMER', 'koi.water.submit'), farm.role_allows_farm('OBSERVER', 'koi.water.submit');  -- 期望 t | f
SELECT farm._history_contract_ok();                                            -- 与执行前相同
```

Nginx：农事 3 条（已写进 `deploy/farm/nginx-farm-route-map.conf.example`），同步到两台现网的 map 并 `nginx -t && nginx -s reload`：

- `POST /api/iot/farm/v1/organizations/{uuid}/units/{uuid}/koi/manual-readings`（填一条）
- `GET /api/iot/farm/v1/organizations/{uuid}/units/{uuid}/koi/manual-readings`（列表，`?indicator=&limit=` 走查询串，map 用 `$uri`）
- `POST /api/iot/farm/v1/organizations/{uuid}/koi/manual-readings/{uuid}/voids`（作废）

回退：先把 API 切回不含这三个接口的 release，**切回后立刻**执行 down（顺序 043 → 042 → 041 → 040，见 10.20.5）：
旧代码 + 041 还在的这段时间，水产养殖公司的“职责与权限”里会多出 `koi_water` 项，窗口越短越好。
**down 会删表，已填的手工读数随之丢失**，需要保留时先导出；
`koi_water` 项、它的职责默认和个人调整一并删掉，`farm.ensure_runtime_task_actor` 恢复 013 定义；职责版本号不回退（只是多 +1）。

## 10.17 锦鲤通道：鱼池列表与鱼池看板（2026-11-26，已上线 2026-11-27）

锦鲤养殖场的小程序首页改看鱼池看板：18 项指标（核心 / 重要 / 稳定性 / 手工测试四组）按评级范围
`2026-11-25.1`（`koi_indicators.RANGES_VERSION`）给出 优秀 / 正常 / 注意 / 危险，读数停更、异常、未接入、还没测、
缺少原始数据各有说明，不给评级；另给若干句提示（非离子氨、日波动、KH / GH、余氯偏离时，以及水温低于 12℃ 的越冬提示）。
设计：`docs/plans/KOI_CHANNEL_DESIGN_20261125.md`；计划：`docs/plans/KOI_CHANNEL_PHASE1_PLAN_20261126.md` Task 6。

- **不需要迁移**：只读现有函数 `farm.overview_iot`（最新读数）、`farm.iot_unit_telemetry`（水温、pH 过去 24 小时序列）
  和 041 的 `farm.koi_manual_readings`（最近一条未作废的手工数）。**顺序：041 → 切代码**。
- 鱼池列表（`/koi/pools`）只做两次查询（一次 `farm.overview_iot` 取全部鱼池的最新读数、一次取各池最近的手工数），
  **不取 24 小时序列**，耗时不随鱼池数线性增长；因此列表上的注意 / 危险项数不含“水温日变化”“pH 日波动”两项（看板照常显示）。
  列表按池名里的数字排序（1号、2号、…、10号）。
- 权限：两条都按“看读数”（`iot.telemetry.read`，与 `GET …/units/{uuid}/iot/series` 相同）；水产养殖公司调用一律 409 `KOI_ONLY`
  （缺“看读数”的成员会先被 403 拦下，读接口接受这一顺序）；别家公司 / 不在范围的鱼池 404。
- 读数函数出错时看板照常返回（对应指标按“未接入”/“数据不足 12 小时”），日志记一条
  `koi board: latest|series query failed`，按此关键字排查。

Nginx：农事 2 条（已写进 `deploy/farm/nginx-farm-route-map.conf.example`），同步到两台现网的 map 并 `nginx -t && nginx -s reload`：

- `GET /api/iot/farm/v1/organizations/{uuid}/koi/pools`（鱼池列表，带各池注意 / 危险项数）
- `GET /api/iot/farm/v1/organizations/{uuid}/units/{uuid}/koi/board`（鱼池看板）

回退：API 切回上一 release 即可（无数据变更）；新版小程序在旧后端上锦鲤首页取不到看板。

## 10.18 锦鲤通道：指标详情（2026-11-26，已上线 2026-11-27）

小程序点任一指标进入详情页：当前值和档位、建议范围（优秀 / 正常 / 注意 + 危险区）、本鱼池该指标已开启的预警线、
最近一天 / 三天 / 七天 / 一个月曲线（分段数 48 / 72 / 84 / 120，每段取最新一个读数）、手工读数点、当天分析
（上海时间当天 0 点到现在的最低 / 最高及时间、均值、最大差值，比上一小时 / 昨天同一时刻 / 上周同一时刻：取对比时刻前后
30 分钟内最近的点，没有为 null）、同一鱼池核心指标里的其他项、三段固定说明文字。非离子氨曲线由氨氮、pH、水温三路按段对齐后逐段计算；
水温日变化、pH 日波动曲线每天一个点（当天跨度不足 12 小时的那天不给，最近一天为空）。
设计：`docs/plans/KOI_CHANNEL_DESIGN_20261125.md` 7.3；计划：`docs/plans/KOI_CHANNEL_PHASE1_PLAN_20261126.md` Task 7。

- **不需要迁移**：只读 `farm.overview_iot`、`farm.iot_unit_telemetry`、`farm.alert_items`（预警线）和 041 的 `farm.koi_manual_readings`。
  **顺序：041 → 切代码**。
- 权限：“看读数”（`iot.telemetry.read`）；水产养殖公司 409 `KOI_ONLY`；别家公司 / 不在范围 / 不是塘 / 未知指标 404；
  `range` 只能是 `1d|3d|7d|30d`，其他 422。返回里的 `can_submit_manual` / `can_configure_alert` 与看板同义。
- 一次详情的 `farm.iot_unit_telemetry` 查询次数：非离子氨最多 9 次（三路 × 曲线 / 当天 / 上周，3 / 7 / 30 天），
  最近一天 6 次（曲线由当天分析的 294 段在本地重新分成 48 段，不再单独查）；其他探头指标最近一天 2 次、其余范围 3 次；
  水温日变化 / pH 日波动 2–3 次；手工指标 0 次。读数函数出错照常返回空曲线，日志关键字仍是 `koi board: series query failed`。

Nginx：农事 1 条（已写进 `deploy/farm/nginx-farm-route-map.conf.example`），同步到两台现网的 map 并 `nginx -t && nginx -s reload`：

- `GET /api/iot/farm/v1/organizations/{uuid}/units/{uuid}/koi/indicators/{key}`（`key` 为小写字母、数字、下划线，1–32 位）

回退：API 切回上一 release 即可（无数据变更）；新版小程序在旧后端上详情页报“资源不存在”。

## 10.19 锦鲤通道：默认预警线自动开启与每日摘要（2026-11-26，已上线 2026-11-27）

锦鲤鱼池接上探头后默认预警线自动开启（只开预警级：推小程序和服务号；严重线留空，**不发短信**，养殖场可在设置页自己加），
每口鱼池每天在当地时间 6 点后生成一段摘要显示在看板上。由新的例行任务 `koi-routine` 完成（每轮先开预警，再补摘要）。
设计：`docs/plans/KOI_CHANNEL_DESIGN_20261125.md`；计划：`docs/plans/KOI_CHANNEL_PHASE1_PLAN_20261126.md` Task 8。

- `sql/baseline/next/042_koi_alert_defaults_and_summary.sql`（回退 `rollback/042_koi_alert_defaults_and_summary_down.sql`）：
  1. `farm.alert_seed_defaults` 取 005 定义原样复制，加锦鲤分支：锦鲤公司第一次打开预警设置时补 10 条只有预警线的默认值
     （水温 4–30、溶解氧 ≥5、pH 6.5–9.0、氨氮 / 亚硝酸盐 ≤0.25、硝酸盐 ≤80、ORP 200–500、盐度 ≤5000、浊度 ≤20、蓝绿藻 ≤20000）；
     水产养殖公司仍是原来的 5 条、数值不变；已有默认值的公司（水产养殖改成锦鲤）原有规则不动；
  2. 新表 `farm.koi_alert_seeded`（每塘每指标“已自动开启过一次”，之后养殖场关掉或删掉不会被再次打开）、
     `farm.koi_daily_summaries`（每塘每天一条摘要）。都开并强制行级安全 `company_boundary`，`huahai_farm_runtime` 只有 SELECT / INSERT；
  3. `farm.runtime_task_scopes` 取 006 定义原样复制，只加任务名 `koi-routine`（只挑锦鲤公司、且有在用的塘）。
  不改系统任务账号（它已有看读数、看预警、改提醒设置三项），不涉及历史投影函数指纹契约，可重复执行。
- **顺序：040 → 041 → 042 → 043 → 切代码 → 启用 koi-routine 任务。** 新代码启动时核对 042 的两张表（缺则启动失败，同 005 的做法），
  看板的 `summary` 读摘要表。
- 自动开启**一律用锦鲤默认预警线**（上面 1. 的 10 条，与 042 锦鲤分支同一组数，代码里是 `koi_alerts.KOI_DEFAULT_LINES`），
  不读公司默认值：水产养殖改成锦鲤的公司，公司默认值仍是水产养殖的 5 条（如水温低于 15℃ 预警），自动开启照样按锦鲤的 10 条；
  公司默认值和已有提醒项都不动。
- 指标选项：硝酸盐（41212）、ORP（41213）只在锦鲤公司出现。水产养殖公司在提醒设置、首页指标设置、塘口规则、规则中心、
  固定基线、规则导入、鱼种阶段标准、水质报告选项里看到的指标与改动前一致；保存时选这两个编码一律 422 拒绝
  （提醒设置 `UNKNOWN_METRIC`，其余 `VALIDATION_FAILED`）。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/042_koi_alert_defaults_and_summary.sql
```

执行后核对（以 huahai_owner）：

```sql
SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class
 WHERE oid IN ('farm.koi_alert_seeded'::regclass, 'farm.koi_daily_summaries'::regclass);   -- 期望两行 t | t
SELECT has_table_privilege('huahai_farm_runtime', 'farm.koi_daily_summaries', 'UPDATE,DELETE');  -- 期望 f
SELECT pg_get_functiondef('farm.runtime_task_scopes(text,uuid,uuid,integer)'::regprocedure) LIKE '%koi-routine%';  -- 期望 t
SELECT farm._history_contract_ok();                                            -- 与执行前相同
```

例行任务（systemd 候选：`deploy/farm/huahai-farm-koi-routine.service.example` + `farm-koi-routine.env.example`，
间隔由 env 文件的 `HUAI_FARM_TASK_INTERVAL_SECONDS` 填写，建议 600）：

```bash
python -m huahai_iot_farm.runtime_tasks --task koi-routine --interval-seconds 600 --all-companies --execute
```

- 间隔建议 600 秒：新接探头最多 10 分钟后默认预警生效；摘要在当地时间 6 点后的第一轮生成，当天已有则跳过。
  摘要分批生成：每批一个事务、最多 3 口塘（模型在事务内调用），每轮最多 20 批，没轮到的塘下一轮接着做。
  过去 24 小时有数据不足 12 小时、或探头序列读取出错的塘**本轮不写**（看板 summary 为 null，小程序显示“今天的摘要还没生成”），
  后面的轮次数据够了再生成；日志 `koi summary: series read failed, retry later`。
  “有探头读数”的口径与提醒设置页“探头状态正常”相同（已绑定且有质量合格的读数）；每塘提醒项满 12 项时不再自动加。
- **每日摘要用模型的三个开关**（三个都打开才调模型）：
  `HUAI_FARM_KOI_SUMMARY_LLM_ENABLED=true`、`HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED=true`、`HUAI_SENSOR_VISION_API=bailian`；
  模型连接沿用 `farm-common.env` 里的 `HUAI_SENSOR_VISION_{ENDPOINT,ALLOWED_ORIGIN,MODEL,KEY_FILE}`（模型只能是 `qwen3-vl-plus` / `qwen3.8-flash`）。
  三个开关都开但连接配置不合法时任务启动即失败（不悄悄退回）。
- **不开模型也能用**：摘要出规则文字（“过去 24 小时各项指标都在正常范围。” /
  “过去 24 小时有 N 项指标需要留意：……”），看板照常显示，`source="RULE"`。模型超时（单次 20 秒）、出错、写的内容
  数字没有出处 / 含药名 / 长度不在 20–300 字时同样改用规则文字，日志记 `koi summary: model unavailable` 或
  `koi summary: model text rejected`。只有 `source="AI"` 时小程序显示“AI 生成，仅供参考”。
- 发给模型的只有该鱼池过去 24 小时的指标统计（名称、单位、最低 / 最高 / 平均及时刻、评级、预警记录），不含公司、塘名或人员信息。

回退：先停 `koi-routine` 任务、API 切回上一 release，再执行 down（先 043 再 042，见 10.20.5）。down 删两张新表（已生成的摘要随之丢失），
`farm.alert_seed_defaults` / `farm.runtime_task_scopes` 恢复原定义；**已自动开启的提醒项和锦鲤公司已补的默认值不删**
（属于养殖场的设置，回退后照常生效，可在设置页改）。

## 10.20 锦鲤通道：公司类型（040）、作废授权收窄（043）、指标目录登记与上线顺序（2026-11-26，已上线 2026-11-27；10.20.3 指标登记未记录执行）

### 10.20.1 公司类型（040）

- `sql/baseline/next/040_org_business_type.sql`（回退 `rollback/040_org_business_type_down.sql`）：
  `iot.organizations.business_type`（`AQUACULTURE` 默认 / `KOI`），已有公司全部是水产养殖、行为不变；
  `admin_rpc.open_company` 换成 7 参数签名（末尾 `p_business_type`，默认水产养殖，原 6 参数版本删掉）；
  公司 JSON / 公司列表带类型、`update_organization` 认 `business_type`；`farm.company_business_type()` 给农事运行账号读当前公司类型。
  不涉及历史投影函数指纹契约，可重复执行。
- **执行前后都在测试服务器上核一次历史契约**（两次结果必须相同，期望 `t`）：

```bash
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行前，记下结果
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/040_org_business_type.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行后，与执行前相同
```

执行后核对（以 huahai_owner）：

```sql
SELECT business_type, count(*) FROM iot.organizations GROUP BY 1;            -- 期望只有 AQUACULTURE（上线前没有锦鲤公司）
SELECT to_regprocedure('admin_rpc.open_company(text,text,text,text,text,uuid,text)') IS NOT NULL,
       to_regprocedure('admin_rpc.open_company(text,text,text,text,text,uuid)') IS NULL;          -- 期望 t | t
SELECT has_function_privilege('huahai_farm_runtime', 'farm.company_business_type()', 'EXECUTE'); -- 期望 t
```

- **040 之后不要再执行 011**（`011_company_opening.sql`）：011 会重新建出 6 参数的 `admin_rpc.open_company`，
  与 040 的 7 参数版本并存；后台开通公司时 6 个参数的调用同时匹配两个重载，报“函数不唯一”，开通公司失败。
  误跑了就再执行一次 040（040 会删掉 6 参数版本）。
- 回退：down 开头有守卫——**042 还在时拒绝执行**（报“先回退 042”）：042 的 `farm.alert_seed_defaults` /
  `farm.runtime_task_scopes` 用到公司类型，先删公司类型会让**所有公司**的默认阈值补齐和例行任务报错。
  041 不依赖 040，可以在 041 还在时回退 040，但按整体倒序回退最稳妥（10.20.5）。down 会删掉类型列（锦鲤公司回退后都按水产养殖使用）。

### 10.20.2 手工读数作废授权收窄（043）

- `sql/baseline/next/043_koi_manual_void_columns.sql`（回退 `rollback/043_koi_manual_void_columns_down.sql`）：
  041 给 `huahai_farm_runtime` 的是 `farm.koi_manual_readings` 整表 UPDATE；业务上只有“作废”改行，
  043 收回整表 UPDATE，改成只给 `UPDATE (voided_at, voided_by)`。SELECT / INSERT 不变，仍没有 DELETE。不改数据，可重复执行。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/043_koi_manual_void_columns.sql
```

```sql
SELECT has_table_privilege('huahai_farm_runtime', 'farm.koi_manual_readings', 'UPDATE'),                   -- 期望 f
       has_column_privilege('huahai_farm_runtime', 'farm.koi_manual_readings', 'voided_at', 'UPDATE');      -- 期望 t
```

- 回退：down 恢复整表 UPDATE（041 已回退、表不存在时什么都不做）。旧代码只改作废两列，043 在不在都能用。

### 10.20.3 硝酸盐 / ORP 指标目录登记（scripts/register_koi_metric_catalog.py）

锦鲤的硝酸盐（41212）、ORP（41213）要登记进运行时指标目录（变成可用）后，看板、提醒设置才能用到这两项。
脚本只走后台已鉴权的审批接口（ADD → review → apply，幂等键稳定），不直接写 SQL、不下发设备命令；
默认只检查，`--apply` 才登记；已存在但字段不一致的指标不覆盖，直接报错。

- **只在本次修复（水产养殖公司各处指标目录去掉 41212 / 41213，10.19）部署之后再登记。** 旧代码不按公司类型过滤指标目录，
  先登记会让水产养殖公司的首页指标设置、塘口规则、规则中心、鱼种标准、水质报告选项里多出这两项。
- 先空跑看结果，再登记：

```bash
python scripts/register_koi_metric_catalog.py --client-helper <后台客户端脚本>            # 只检查：期望 missing_codes=[41212, 41213]
python scripts/register_koi_metric_catalog.py --client-helper <后台客户端脚本> --apply    # 登记
python scripts/register_koi_metric_catalog.py --client-helper <后台客户端脚本>            # 再检查：期望 missing_codes=[]
```

- 登记后核对：水产养殖公司 `GET …/overview-settings` 的 `metric_options` 里没有 41212 / 41213；锦鲤公司有。

### 10.20.4 跨仓库发布顺序

1. 数据库：**040 → 041 → 042 → 043**，紧挨着下一步执行（041 不能提前，原因见 10.16）；
2. 后端 API（含 `koi-routine` 任务的代码），切换后再启用 `koi-routine` 定时任务（10.19）；
3. 后台前端（admin-web）：**必须在后端之后**——新后台开通公司会带 `business_type`，旧后端的请求模型不认这个字段，
   开通公司直接 422；
4. 小程序：在后端之后（新小程序配旧后端时，`bootstrap` 里没有公司类型，所有公司按水产养殖显示，不出错）；
5. 本次修复部署完成后，按 10.20.3 登记硝酸盐 / ORP 指标目录。

### 10.20.5 回退顺序

先停 `koi-routine` 任务 → 小程序、后台前端回到上一版（后台前端先于后端回退，否则新后台 + 旧后端开通公司 422）→
API 切回上一 release → **切回后立刻**执行 down：043 → 042 → 041 → 040（040 的 down 在 042 还在时会拒绝执行）。
旧代码 + 041 还在的这段时间，水产养殖公司的“职责与权限”里会多出 `koi_water` 项，所以 down 紧跟在切 API 之后。
已登记的 41212 / 41213 指标目录不必回退（旧代码下水产养殖公司会看到这两项，可在指标目录审批里停用）。

### 10.20.6 上线检查清单（锦鲤）

- 锦鲤公司的探头**必须走采集登记（登记 / 部署）**接入，不能只做旧式测点绑定（只有 `farm.unit_point_bindings`）：
  旧式绑定的探头读数会出现在看板、鱼池列表和每日摘要上（可能显示“危险”），但默认预警线**不会自动开启**、也不会出预警
  （验收记录 O1）。上线前对每个锦鲤鱼池核一遍：提醒设置页里该塘的探头状态是“正常”而不是“未绑定”。
- 040–043 执行前后 `farm._history_contract_ok()` 相同；040 之后没有再执行 011。
- 指标目录登记（10.20.3）在本次修复部署之后做；登记后水产养殖公司的首页指标设置里没有硝酸盐 / ORP。

## 10.21 锦鲤鱼档案（迁移 044）（2026-11-26，已上线 2026-11-27）

锦鲤养殖场的小程序多一个“我的鱼”：每条鱼一份档案（编号、品种、出生年份、性别、来源、繁殖场、备注、当前鱼池、在养 / 已出售 / 已淘汰 / 已死亡），
可以换池、改状态、记参赛记录、拍照记成长（照片可带体长），也可以删除（软删除：小程序里谁都看不到，库里的数据和照片文件都保留）。
水产养殖公司调这些接口一律 409 `KOI_ONLY`，界面、权限页面、接口返回与改动前一致。
设计：`docs/plans/KOI_CHANNEL_DESIGN_20261125.md`；计划：`docs/plans/KOI_CHANNEL_PHASE2_PLAN_20261126.md`。

- `sql/baseline/next/044_koi_fish.sql`（回退 `rollback/044_koi_fish_down.sql`）：
  1. 新表四张：`farm.koi_fish`（鱼档案；编号同公司内不分大小写唯一，已删除的鱼不占编号）、`farm.koi_fish_events`（换池与状态流水，只增不改）、
     `farm.koi_fish_shows`（参赛记录，只作废）、`farm.koi_fish_photos`（鱼照片：原图 + 可选小图、拍照时的鱼池、体长，只作废）。
     都开并强制行级安全 `company_boundary`，收回 PUBLIC；`huahai_farm_runtime` 只有 SELECT / INSERT 和按列的 UPDATE（同 043 的做法），
     没有整表 UPDATE、没有 DELETE；
  2. 权限清单新项 `koi_fish`“管理鱼档案（锦鲤）”（农事码 `koi.fish.manage`，第 2 类日常、d 层；只在平台“职责设置”和锦鲤公司的页面显示）。
     职责默认只在这一项第一次建立时写入：公司超级管理员、场长、技术员、养殖员（其余职责没有），并把这四个职责的版本 +1；
     之后由平台“职责设置”维护，重复执行不覆盖。看鱼档案用现有的“看记录”（`photos.read`），删除鱼、作废别人录的照片 / 参赛记录
     用现有的“撤销照片”（`photos.void`），不再新增权限项；
  3. `farm.ensure_runtime_task_actor` 取 041 定义原样复制、拒绝清单末尾加 `koi.fish.manage`；已有系统任务账号补这一条拒绝。
  不涉及历史投影函数指纹契约，可重复执行。
- **顺序：（040–043 已上线）→ 044 → 紧接着切后端代码。** 本批同时上线的 045（10.22）可提前任意时间执行：
  本批整体为“045（任意时间提前）+ 044（切代码前一刻）→ 后端”。
  - 新代码启动时检查这四张新表（`runtime.py` 的启动必需表清单），缺表启动即失败（`FARM_MIGRATION_CONTRACT_REQUIRED`）；
  - （已在运行的新进程才会遇到，见下文回退）新代码的素材下载授权（`media._asset_access`）会查 `farm.koi_fish_photos`，
    表不在时**所有**走到这一步的素材下载（含水产养殖公司的照片 / 文件）都会出错；
  - **044 不能提前很久执行**：旧代码不认识新职责项 `koi_fish`。旧代码读职责清单（农事接口 `/role-definitions`）直接取 `farm.role_default_items`，
    只去掉 `koi_water`，所以**所有公司**（含水产养殖）的接口返回里，场长 / 技术员 / 养殖员的默认项会带上 `koi_fish`。
    **窗口内不要在平台“职责设置”保存场长 / 技术员 / 养殖员**：旧后台的权限目录里没有 `koi_fish`，保存时提交的清单不含它，
    会把 `koi_fish` 从该职责默认里**静默删掉（不报错）**；切到新代码后重跑 044 也不会补回（职责默认只在这一项第一次建立时写），
    需要到平台“职责设置”手工打开“管理鱼档案（锦鲤）”。（公司超级管理员职责不可编辑，不受影响。）
    （旧代码算有效权限、个人调整时不认这一项，不会多出 `koi.fish.manage`。）所以 044 放在切代码前一刻执行，窗口越短越好（同 10.16 对 041 的说明）。
- **执行前后各核一次历史契约**（两次结果必须相同）：

```bash
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行前，记下结果
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/044_koi_fish.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行后，与执行前相同
```

执行后核对（以 huahai_owner）：

```sql
SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class
 WHERE oid IN ('farm.koi_fish'::regclass, 'farm.koi_fish_events'::regclass,
               'farm.koi_fish_shows'::regclass, 'farm.koi_fish_photos'::regclass);           -- 期望四行 t | t
SELECT has_table_privilege('huahai_farm_runtime', 'farm.koi_fish', 'UPDATE'),
       has_table_privilege('huahai_farm_runtime', 'farm.koi_fish_photos', 'DELETE'),
       has_column_privilege('huahai_farm_runtime', 'farm.koi_fish_photos', 'voided_at', 'UPDATE');  -- 期望 f | f | t
SELECT role_code FROM farm.role_default_items WHERE item_key = 'koi_fish' ORDER BY 1;
-- 期望 4 行：COMPANY_ADMIN / FARMER / MANAGER / TECHNICIAN
SELECT farm.role_allows_farm('FARMER', 'koi.fish.manage'), farm.role_allows_farm('OBSERVER', 'koi.fish.manage');  -- 期望 t | f
```

- 照片：小程序走现有通用上传，原图存在农事照片私有目录（`farm-api.env` 的 `HUAI_FARM_PRIVATE_STORAGE_ROOT`，填 `<私有目录>`）；
  登记时后端生成小图（最长边 640 的 JPEG），**小图放在同一个私有目录，文件名是小图编号**（由原图编号固定推出）；
  列表和成长记录用小图，点开才取原图。小图生成失败（坏文件、像素过大、写文件出错）不影响登记，这张照片没有小图，列表退回用原图；
  日志关键字 `koi thumbnail skipped`。照片下载跟着鱼当前所在鱼池的负责范围授权，照片作废或鱼已删除后下载返回 404。
- **Pillow 是生成小图的依赖**：目前不是直接依赖，是经 `pdfplumber`、`reportlab` 传递装进来的（见 `uv.lock`）。
  生产缺 Pillow 时只是不生成小图（日志 `koi thumbnail skipped: Pillow unavailable`），登记和下载照常。
  上线前在 API 的虚拟环境里核一次：`<API虚拟环境>/bin/python -c "import PIL; print(PIL.__version__)"`。
- 磁盘：照片只增不删。平台后台“系统健康”页的“磁盘”一项改为真实检查照片私有目录所在磁盘（只在健康页显示，**不主动发消息**）：
  用到八成显示 `ATTENTION` / `DISK_USAGE_HIGH`（“警告”），九成显示 `ATTENTION` / `DISK_USAGE_CRITICAL`（message 写“严重”）；
  后台拿不到照片私有目录时显示 `UNVERIFIED` / `DISK_PROBE_NOT_CONFIGURED`，检查出错 `UNVERIFIED` / `DISK_PROBE_FAILED`。
  目录取自农事服务已有的私有目录配置，不新增环境变量。上线后打开健康页确认“磁盘”不是 `DISK_PROBE_NOT_CONFIGURED`，之后定期看一眼。
- 鱼列表分批返回（每批默认 50、最多 100，没有总数上限；可按鱼池、品种筛选）；只负责部分鱼池的成员只看到那些鱼池里的鱼。

Nginx：农事 13 条（已写进 `deploy/farm/nginx-farm-route-map.conf.example`，农事路由总数 251 → 264），同步到边缘与中继两台现网的网关路由清单（map）
并 `nginx -t && nginx -s reload`。都在 `/api/iot/farm/v1/organizations/{uuid}` 下：

- `GET …/koi/fish-options`（建档选项：品种、性别、来源、状态、我看得到的在用鱼池）
- `GET …/koi/fish`（鱼列表，`?status=&unit_id=&variety=&q=&offset=&limit=` 走查询串，map 用 `$uri`）
- `POST …/koi/fish`（建档）
- `GET …/koi/fish/{uuid}`（鱼详情：照片、参赛记录、换池与状态流水）
- `POST …/koi/fish/{uuid}/profile`（改资料）
- `POST …/koi/fish/{uuid}/moves`（换池）
- `POST …/koi/fish/{uuid}/status`（改状态）
- `POST …/koi/fish/{uuid}/shows`（加参赛记录）
- `POST …/koi/fish-shows/{uuid}/voids`（作废参赛记录）
- `POST …/koi/fish/{uuid}/photos`（登记照片）
- `POST …/koi/fish-photos/{uuid}/voids`（作废照片）
- `POST …/koi/fish-photos/{uuid}/length`（补 / 改体长）
- `POST …/koi/fish/{uuid}/deletion`（删除鱼，确认码须与鱼的编号一致）

没有 DELETE 路由。

发布顺序：数据库 044 → 后端 API（紧接着）→ 网关路由 13 条 → 小程序**后上**（新小程序配旧后端时“我的鱼”取不到数据）。
小程序上传开发版由 Claude 做，体验版、提审、发布由用户在微信后台操作。

回退：小程序回到上一版 → **先把 API 切回不含鱼档案的 release** → 再执行 down
（反过来先执行 down，新代码会因缺表启动失败、素材下载出错）：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/044_koi_fish_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 与回退前相同
```

- **库里有任何鱼档案数据（任一公司的鱼、流水、参赛记录、照片，含已删除的鱼）时 down 会拒绝执行并报错**：删表会永久丢掉鱼档案和照片登记
  （照片是训练数据）。确需回退时先导出备份、经用户确认后人工清空四张表再执行。照片原图和小图文件不随回退删除，留在私有目录里。
- down 删四张表、`koi_fish` 项及其职责默认和个人调整，`farm.ensure_runtime_task_actor` 恢复 041 定义；职责版本号不回退（只是多 +1）。
  旧代码 + 044 还在的这段时间，所有公司的农事接口 `/role-definitions` 返回里会带上 `koi_fish`，窗口内同样不要在平台“职责设置”保存场长 / 技术员 / 养殖员，所以 down 紧跟在切 API 之后。

## 10.22 锦鲤曲线快速读取（迁移 045）（2026-11-27，已上线 2026-11-27）

真实密度（每路 30 秒一条）下，锦鲤看板约 5.7 秒、指标详情 7 天 / 30 天曲线 20–260 秒（小程序 20 秒超时）。
原因是 `farm.iot_unit_telemetry` 先把盒子 / 基地全部通道的原始读数扫出来逐条判断归属再分段。
045 新增锦鲤专用的 `farm.koi_unit_telemetry`，**结果与 `farm.iot_unit_telemetry(…, false, …)` 完全相同（返回的 jsonb 相等）**（同样的权限、两条来源、
绑定有效期、受管登记、配置版本、按段取最新、返回列），只是只按“盒子 + 通道”走索引取这一路，并把归属判断改成按登记时间点分段各判断一次。
锦鲤看板、指标详情、每日摘要改调新函数；`farm.iot_unit_telemetry` 及水产公司的曲线、大屏、历史投影一字未改。

- `sql/baseline/next/045_koi_fast_series.sql`（回退 `rollback/045_koi_fast_series_down.sql`）：只加一个函数，属主 `huahai_farm_iot_read_owner`、
  SECURITY DEFINER，只授 EXECUTE 给 `huahai_farm_runtime`。不动数据，不涉及历史投影函数指纹契约，可重复执行。
- **本批上线顺序：045（可提前任意时间执行）+ 044（切代码前一刻执行，见 10.21）→ 后端代码**。
  新代码启动自检（`runtime.py` 启动必需函数清单）要求有 `farm.koi_unit_telemetry`，缺函数启动即失败（`FARM_IOT_READ_CONTRACT_REQUIRED`）；
  旧代码不调它，所以 045 早执行没有影响。**测试库、演练库也一样：用含 045 调用的新代码启动之前，先在该库执行 045。**
- 执行（以 huahai_owner 或超级用户；前后各核一次历史契约，两次结果必须相同）：

```bash
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行前，记下结果
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/045_koi_fast_series.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行后，与执行前相同
```

执行后核对：

```sql
SELECT pg_get_userbyid(proowner), prosecdef, proacl FROM pg_proc
 WHERE oid = 'farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer)'::regprocedure;
-- 期望 huahai_farm_iot_read_owner | t | {…huahai_farm_runtime=X/…}，没有 PUBLIC（=X）
SELECT has_function_privilege('huahai_farm_runtime',
  'farm.koi_unit_telemetry(uuid,integer,bigint,bigint,uuid,text,integer)', 'EXECUTE');      -- 期望 t
```

上线后抽一口锦鲤池核对结果相同（以 huahai_owner，在一个只读事务里设好公司与成员上下文后执行；两条返回应完全相同）。
必须用 REPEATABLE READ：默认的 READ COMMITTED 下两次调用各取一次快照，中间有新读数入库（每路 30 秒一条）就会多出一段、比较为 f，
而这不是函数不等价；REPEATABLE READ 让两次调用看同一个快照：

```sql
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL ROLE huahai_farm_runtime;
SELECT set_config('farm.organization_id','<锦鲤公司ID>',true), set_config('farm.actor_id','<该公司在职成员ID>',true);
SELECT farm.koi_unit_telemetry('<池ID>',41206,<since_ms>,<until_ms>,'<盒子ID>','<通道ID>',48)
     = farm.iot_unit_telemetry('<池ID>',41206,<since_ms>,<until_ms>,false,'<盒子ID>','<通道ID>',48);   -- 期望 t
ROLLBACK;
```

- **锦鲤盒子与探头一律走采集登记接入**（`collection_service` 部署 + 登记探头；计划文档 R12，用户定 2026-11-27）。
  **不要先做显式测点绑定再补登记**：同一路探头在切换时间点前后既有“显式绑定”又有“采集登记”的读数，来源身份不同，
  读数函数报 `SCREEN_SOURCE_IDENTITY_REQUIRED`，跨这个时间点的曲线（最长 30 天范围内）为空。此时指标详情返回
  `series_notice`“探头来源切换中，这段时间的曲线暂不可用”，看板 notices 追加 `{key:"source_switching", level:"INFO",
  text:"探头来源切换中，部分曲线暂不可用"}`，每日摘要按数据不足处理；日志关键字 `reason_code=SCREEN_SOURCE_IDENTITY_REQUIRED`
  （带塘、指标、时间范围）。
- 函数内 `SET work_mem = 32MB`（只在这个函数里生效）：30 天一路约 9 万行在内存里分组，不再写临时盘
  （本机实测 16MB / 32MB / 64MB 都不写临时盘，4MB 时写约 47MB 临时文件；取 32MB 留余量）。
  单次调用（30 天、一路）实测内存峰值约 30–40MB（物化的原始行约 10–15MB、最大的排序 11MB、其余节点不到 7MB）；
  work_mem 是每个排序 / 哈希节点各自的上限，理论最坏约 4–5 × 32MB。**估总内存时按“单次峰值 × API 连接池并发数”算**
  （例如连接池 20、同时都在看 30 天曲线，约 0.6–0.8GB），上线前对照服务器内存核一次。
- 回退：**先把 API 切回不含 045 调用的 release**，再执行 down（反过来先 down，新代码启动自检失败、锦鲤曲线读出错按没有数据显示）：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/045_koi_fast_series_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 与回退前相同
```

## 10.23 锦鲤鱼的视频（迁移 046）与私有文件目录迁到数据盘（2026-11-27，046 已上线 2026-11-27；10.23.2 迁数据盘未做）

锦鲤养殖场的“我的鱼”里，每条鱼除了照片还能拍短视频：小程序拍摄最长 30 秒，单个文件最大 20MB（20,000,000 字节，沿用现有上传链路），
每条鱼最多 10 段有效（未作废）视频，满了返回 409 `KOI_FISH_VIDEO_LIMIT`“这条鱼已经有 10 段视频了，请先作废旧的再拍”。
视频不带体长，不参与鱼列表封面和“最近体长”。手机里待上传的视频合计超过 100MB 时小程序不让再拍。
**作废的视频、已删除鱼的视频，文件真删**（视频、封面、封面小图三个文件），在作废 / 删鱼满一小时后由 `koi-routine` 删；
**照片文件仍一律保留**（训练数据）。水产养殖公司的上传、照片、文档、点数行为一字不变。
计划：`.superpowers/sdd/KOI_FISH_VIDEO_PLAN_20261127/`。

- `sql/baseline/next/046_koi_fish_video.sql`（回退 `rollback/046_koi_fish_video_down.sql`），只改 `farm.koi_fish_photos` 一张表：
  1. 新列：`media_kind`（`PHOTO` / `VIDEO`，已有行默认 `PHOTO`）、`duration_s`（视频时长，0.1–31.0 秒；小程序拦 30 秒，留 1 秒误差）、
     `cover_asset_id`（视频封面，外键指向同公司 `farm.media_assets`，写法同 044 的 `asset_id`）、`files_purged_at`（视频文件已删的时间）；
  2. 约束：照片不带时长、封面、清文件时间；视频必须带时长和封面、不带体长；部分唯一索引 `koi_fish_photos_cover_key`（一个封面只属于一段视频）、
     部分索引 `koi_fish_photos_video_active`（数每条鱼的有效视频）；
  3. `huahai_farm_runtime` 只多一列按列 UPDATE `(files_purged_at)`，仍没有整表 UPDATE、没有 DELETE。
  已有数据不变（旧行都是照片），不涉及历史投影函数指纹契约，可重复执行。前提：044 已执行。
- **加外键会短暂对 `farm.media_assets` 取 SHARE ROW EXCLUSIVE 锁**（这段时间所有公司的上传登记、素材状态更新会等锁），
  选业务低峰执行；脚本已设 `lock_timeout = 5s`、`statement_timeout = 30s`，等不到锁会报错整体回滚，换个时间重跑即可。
- **044 与 046 的关系**：044 重复执行时会对四张鱼档案表 `REVOKE ALL … FROM huahai_farm_runtime` 再重新授权，
  **会把 046 的 `GRANT UPDATE (files_purged_at)` 一起收掉**。所以**以后只要重跑过 044，必须紧接着重跑 046**；
  否则 `koi-routine` 清视频文件时写 `files_purged_at` 报权限错误，只在日志里记“锦鲤视频文件清理失败，下一轮重试”，不影响预警和摘要。
  因为是先删文件、后写时间，这一批（每公司最多 200 段，按编号排序）的文件其实已删，但事务回滚、时间没记上，
  下一轮又选中同一批、又失败，**卡死在这一批，排在后面的作废视频文件永远删不到**；补跑 046 后自动恢复。
- 视频上传规则（`media.py`）：只放行 `video/mp4`，申请上传票据时就要求是锦鲤公司、本人有“管理鱼档案（锦鲤）”（`koi.fish.manage`），
  否则 422（水产养殖公司申请视频票据一律 422）；校验时核 MP4 文件头（第 4–8 字节 `ftyp`）；
  视频素材不能登记成农事照片、文档整理输入、点数输入、记录附件（422“视频只能用在鱼档案里”）。
  视频下载走鱼照片的授权（跟着鱼当前鱼池的负责范围），视频作废、文件已清、鱼已删除后返回 404。
- **没有新路由，网关不改**。视频登记沿用 044 的 `POST …/koi/fish/{uuid}/photos`（`media_kind=VIDEO`，附件正好 2 个：视频 + 封面），
  作废沿用 `POST …/koi/fish-photos/{uuid}/voids`；上传沿用现有素材内容路由，那条路由的 `client_max_body_size 20m`
  （边缘与中继 `nginx-farm-*.locations.conf.example`）不改。
- 清文件（`koi_fish_photos.purge_video_files`，由 `koi-routine` 每轮最后执行）：每轮每家锦鲤公司最多清 200 段；先删文件、后记 `files_purged_at`，
  中途退出下一轮再删一次（文件已不在不报错）；`farm.media_assets` 行不动，照片文件不动。日志关键字：成功 `锦鲤视频文件已清理 N 段`，
  整轮失败 `锦鲤视频文件清理失败，下一轮重试：公司 <编号>`（带异常堆栈）；
  单个文件删不掉（权限、只读等）时只跳过那一段（不记 `files_purged_at`，下一轮再试），记 warning `锦鲤视频文件删除失败，本段下一轮重试`，同批其他段照常清。`koi-routine` 读 `farm-common.env` 的 `HUAI_FARM_PRIVATE_STORAGE_ROOT`，
  必须与 API 的同一个目录（`farm-api.env`），否则删不到文件。

### 10.23.1 顺序

**备份（第 11 节）→ 执行 046（前后各核一次历史契约）→ 切后端代码 → 重启 `koi-routine` → 小程序后上（放行条件见下） → 正式发布后再登记演示视频。**

- 新后端启动时检查 046 的四列（`farm.koi_fish_photos` 的 `media_kind` / `duration_s` / `cover_asset_id` / `files_purged_at`），
  缺列直接启动失败（`FARM_KOI_FISH_VIDEO_CONTRACT_REQUIRED`）——顺序做反了（先切代码、后执行 046）服务起不来，
  而不是起来后所有公司的照片 / 文件访问 500；补执行 046 后再启动即可。

- 新代码登记视频、清文件都要用 046 的列，所以 046 必须在切代码之前；旧代码不读这些列，046 早执行没有影响
  （046 不改职责清单，没有 10.21 那样的窗口问题，可以提前任意时间执行，但要避开业务高峰，见上文锁说明）。
- 执行（以 huahai_owner 或超级用户；两次契约结果必须相同，生产上期望都是 t）：

```bash
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行前，记下结果
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/046_koi_fish_video.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行后，与执行前相同
```

执行后核对（以 huahai_owner）：

```sql
SELECT attname FROM pg_attribute WHERE attrelid = 'farm.koi_fish_photos'::regclass
   AND attname IN ('media_kind','duration_s','cover_asset_id','files_purged_at') AND NOT attisdropped ORDER BY 1;
-- 期望 4 行
SELECT conname FROM pg_constraint WHERE conrelid = 'farm.koi_fish_photos'::regclass AND conname LIKE 'koi_fish_photos_%' ORDER BY 1;
-- 期望含 cover_asset_fkey / duration_check / kind_check / media_kind_check
SELECT has_table_privilege('huahai_farm_runtime', 'farm.koi_fish_photos', 'UPDATE'),
       has_table_privilege('huahai_farm_runtime', 'farm.koi_fish_photos', 'DELETE'),
       has_column_privilege('huahai_farm_runtime', 'farm.koi_fish_photos', 'files_purged_at', 'UPDATE');  -- 期望 f | f | t
```

- 切后端代码（API 与各 worker 用同一 release）后，重启 `koi-routine`（它跑的是新代码才会清文件）：
  `sudo systemctl restart huahai-farm-koi-routine`，看一轮日志没有 `锦鲤视频文件清理失败`。
- 小程序后上（新小程序配旧后端时，旧后端不认 `media_kind=VIDEO`，登记视频会被拒）。
  **放行条件**：线上 `GET …/koi/fish`（锦鲤公司账号）返回的每条鱼里有 `video_count` 字段，才发布新小程序；没有就说明后端还是旧代码，先别发。
  小程序上传开发版由 Claude 做，体验版、提审、发布由用户在微信后台操作。
- **提审前用户在小程序后台“用户隐私保护指引”里补“麦克风”**（拍视频会录声音；不补提审会被打回，或调用拍摄时报隐私未声明）。
- **演示视频在新小程序正式发布之后再登记**：旧版小程序不认视频，会把视频当成照片显示（点开要按图片预览视频文件，打不开）。
  正式发布前只用开发版 / 体验版自测，测完把测试视频作废。
- 上线后冒烟：锦鲤公司拍一段视频 → 上传 → 鱼详情里能播 → 作废 → 一小时后的下一轮 `koi-routine` 日志出现 `锦鲤视频文件已清理`，
  私有目录里对应的三个文件已不在；水产养殖公司的照片上传不受影响。

### 10.23.2 私有文件目录迁到数据盘（单独一步，执行前要用户再确认）

照片只增不删、视频还会占更多空间。现在服务器上三个 env 文件里都是
`HUAI_FARM_PRIVATE_STORAGE_ROOT=/var/lib/huahai-iot-admin/farm-media`，在系统盘（2026-11-27 剩约 23GB）；
迁到 `/data/huahai-iot-admin/farm-media`（`/data` 剩约 65GB）。这一步与 046 无关，可单独安排，**执行前要用户再确认时间**（要停服务）。

服务都是 `ProtectSystem=strict` + `StateDirectory=huahai-iot-admin`：只有 `/var/lib/huahai-iot-admin` 可写，
**`/data` 下的新目录必须在每个用到它的服务 drop-in 里加 `ReadWritePaths=`，不加就写不进去**（API、各 worker、`koi-routine`）。
另外后端启动时检查这个目录：必须是绝对路径、真实目录（不能是软链接，路径上也不能经过软链接）、属主是服务用户、权限 0700，否则启动失败。

0. 找全 env 文件和用它们的服务（只读；下面是 2026-11-27 线上只读核对的结果，执行当天在服务器上按本步重新核一次，结果可能已变）。
   按**完整旧值**（行尾锚定、排除 `.bak`）在整个 `/etc` 下找：

```bash
sudo grep -rl --exclude='*.bak' '^HUAI_FARM_PRIVATE_STORAGE_ROOT=/var/lib/huahai-iot-admin/farm-media$' /etc
```

   **必须正好 3 个文件；不是 3 个就停下来问用户**，不要继续。2026-11-27 线上是：
   `/etc/huahai-iot-admin/farm-lab-source.env`、`/etc/huahai-iot-admin/farm-api.env`、`/etc/huahai-iot-admin/farm-common.env`。
   再查每个文件被哪些 unit 文件 / drop-in 引用（逐个文件替换 `<env文件>`，列出的是 unit 文件和 drop-in 的路径，按文件名对应到服务）：

```bash
sudo grep -rRlF '<env文件>' /etc/systemd/system     # -R 跟随软链（unit 文件可能是软链）
```

   2026-11-27 线上的对应关系：

   | env 文件 | 引用它的服务 |
   |---|---|
   | `farm-lab-source.env` | `huahai-farm-source.service` |
   | `farm-api.env` | `huahai-iot-admin.service`（drop-in `huahai-iot-admin.service.d/91-farm-feature-20261107.conf`）、`huahai-farm-net1-check.service` |
   | `farm-common.env` | `huahai-farm-koi-routine.service`、`huahai-farm-weather.service` 与 `huahai-farm-weather@.service`、`huahai-farm-lab-documents.service` 与 `huahai-farm-lab-documents@.service`、`huahai-farm-quality-reports.service` 与 `huahai-farm-quality-reports@.service`、`huahai-farm-evaluate.service`、`huahai-farm-pond-map.service`、`huahai-farm-notifications.service`、`huahai-farm-kb-recognition.service`（病虫害拍照识别上线后才有，见第 17 节） |

   **只停 / 只启原来在跑的**：表里的服务不一定都在运行（一次性服务、定时触发的服务平时就是 `inactive`），
   原来没在跑的**只加 drop-in、不启动**，否则第 5 步会把本来没在跑的单元拉起来。
   模板服务（`@.service`）要另外记下**正在运行的实例**（停、启要逐个实例做；drop-in 放在 `<名字>@.service.d/`，对所有实例生效）。
   `activating` 也要算上（正在自动重启的实例只看 `active` 会漏掉）：

```bash
# 表里每个非模板服务逐个看当前状态，记下 active / activating 的
for u in huahai-farm-source huahai-iot-admin huahai-farm-net1-check huahai-farm-koi-routine huahai-farm-weather \
         huahai-farm-lab-documents huahai-farm-quality-reports huahai-farm-evaluate huahai-farm-pond-map \
         huahai-farm-notifications huahai-farm-kb-recognition; do
  printf '%s %s\n' "$u" "$(systemctl is-active "$u")"
done
# 模板服务的实例
systemctl list-units --plain --no-legend --state=active,activating \
  'huahai-farm-weather@*' 'huahai-farm-lab-documents@*' 'huahai-farm-quality-reports@*'
# 定时器：有 timer 的服务由 timer 拉起，停服务前先停对应的 timer，否则停完又被拉起来
systemctl list-timers --all --no-pager | grep huahai-farm
```

   把“状态为 `active` / `activating` 的非模板服务 + 上面列出的运行中实例 + 它们对应的、当前 `active` 的 timer”记成一份清单，
   下文叫“第 0 步清单”。**表里所有服务**（不论在不在跑）都要在第 4 步加 drop-in，漏一个就会在该服务里写不进 / 删不掉文件；
   但停（第 1 步）和启（第 5 步）只对第 0 步清单做。
   **不要用 `huahai-*` 之类的通配去停 / 查**：它还会匹配 `huahai-iot`、`huahai-tcp-pilot` 等与本次无关、不能停的服务。

   再找**指向旧目录的沙箱路径配置**（`BindReadOnlyPaths=` / `ReadOnlyPaths=` / `ReadWritePaths=` / `InaccessiblePaths=` 等），
   指向 `/var/lib/huahai-iot-admin/farm-media` 的要在第 4 步一并改成新目录；指向整个 `/var/lib/huahai-iot-admin` 的不动
   （那里还有别的状态文件）；拿不准就停下来问用户（`-R` 跟随软链，unit 文件可能是软链）：

```bash
sudo grep -rRn '/var/lib/huahai-iot-admin' /etc/systemd/system
systemctl cat <服务名>        # 逐个服务确认（含 drop-in）；模板服务用实例名，例如 huahai-farm-weather@<实例>
```

   再确认 `/data` 真是数据盘、开机自动挂载，且新路径上没有软链接（后端启动拒绝路径上有软链接）：

```bash
findmnt -T /data                      # SOURCE 必须是数据盘设备（不是系统盘 / 所在设备），TARGET 是 /data
findmnt -T /                          # 对比：两者 SOURCE 不同
grep /data /etc/fstab                 # 必须有一行，开机自动挂载
# 第 2 步建好目录后再核：输出必须等于它自己
readlink -f /data/huahai-iot-admin/farm-media    # 期望 /data/huahai-iot-admin/farm-media
```

   `findmnt -T /data` 显示的是 `/` 所在设备，或 fstab 里没有 `/data`，就停下来问用户。
1. 有 timer 的先停 timer，再按第 0 步清单逐个停服务（不用通配）：`sudo systemctl stop <第 0 步清单>`；
   停完 `systemctl is-active <第 0 步清单>`，每一个都必须是 `inactive`（或 `failed`），有 `active` / `activating` 就不要往下走。
2. 建目录并复制：

```bash
sudo install -d -o huahai-iot-admin -g huahai-iot-admin -m 0700 /data/huahai-iot-admin /data/huahai-iot-admin/farm-media
sudo rsync -aHAX /var/lib/huahai-iot-admin/farm-media/ /data/huahai-iot-admin/farm-media/
# 核对文件数和普通文件字节总和（两边必须相同；不用 du，目录块大小在两块盘上可能不同）
for d in /var/lib/huahai-iot-admin/farm-media /data/huahai-iot-admin/farm-media; do
  sudo find "$d" -type f | wc -l
  sudo find "$d" -type f -printf '%s\n' | awk '{s+=$1}END{print s+0}'
done
# 逐文件按内容再核一次：期望没有任何输出
sudo rsync -aHAXn --checksum -i /var/lib/huahai-iot-admin/farm-media/ /data/huahai-iot-admin/farm-media/
sudo stat -c '%U %a' /data/huahai-iot-admin/farm-media     # 期望 huahai-iot-admin 700
readlink -f /data/huahai-iot-admin/farm-media              # 期望 /data/huahai-iot-admin/farm-media（等于它自己）
```

3. 改 env：第 0 步找到的 3 个文件里把这一行改成 `HUAI_FARM_PRIVATE_STORAGE_ROOT=/data/huahai-iot-admin/farm-media`（改前各留一份 `.bak`）。
4. 第 0 步表里的**每个**服务（不论原来在不在跑）加 drop-in（API 加在现有的 `huahai-iot-admin.service.d/91-farm-feature-20261107.conf` 里或另建一个 drop-in；
   其余各自 `<服务名>.service.d/`，模板服务是 `<名字>@.service.d/`），
   例如 `sudo systemctl edit huahai-farm-koi-routine`、`sudo systemctl edit huahai-farm-weather@.service` 写入
   （`RequiresMountsFor=` 让服务等 `/data` 挂上再启动，`/data` 没挂上时不会写到系统盘上的空目录里）：

```ini
[Unit]
RequiresMountsFor=/data/huahai-iot-admin/farm-media

[Service]
ReadWritePaths=/data/huahai-iot-admin/farm-media
```

   **例外：`huahai-farm-source` 只加 `[Unit]` 那两行，不加 `ReadWritePaths=`**——它是只读交接
   （`lab_source_handoff.py`：不开放媒体目录），不需要写权限。
   第 0 步 `grep` 找到的指向旧目录的 `BindReadOnlyPaths=` / `ReadOnlyPaths=` / `InaccessiblePaths=` 等，在原文件里改成新目录（改前留 `.bak`）。
5. `sudo systemctl daemon-reload`，**只启动第 0 步清单里的**（原来在跑的服务、运行中的模板实例和原来 active 的 timer）：
   `sudo systemctl start <第 0 步清单>`；原来没在跑的不启动。
   `systemctl is-active <第 0 步清单>` 都是 `active`，日志里没有 `Farm private storage must be …`。
   核对 drop-in 生效（模板服务要对**实例名**执行，例如 `huahai-farm-weather@<实例>`；对模板名查不到）：
   `systemctl show -p ReadWritePaths -p RequiresMountsFor <服务名或实例名>`，含 `/data/huahai-iot-admin/farm-media`
   （`huahai-farm-source` 只看 `RequiresMountsFor`）。
6. 冒烟：小程序或后台**下载一张旧照片**（迁移前就有的）能打开；再上传一张新照片，确认新文件落在 `/data/huahai-iot-admin/farm-media`。
   平台后台“系统健康”页的“磁盘”一项应显示 `/data` 所在磁盘的用量。
7. 旧目录 `/var/lib/huahai-iot-admin/farm-media` **保留 7 天**，期间没有问题再删（删除前再和用户确认）。

回退（迁移后 7 天内，旧目录还在）：

1. **先停**第 0 步清单里的服务和 timer（逐个、不用通配；停之前拷，拷完到停之间的新上传会丢），`systemctl is-active <第 0 步清单>` 都不是 `active` / `activating`。
2. 服务停稳后，把 `/data` 拷回旧目录，**带 `--delete`**：迁移后新上传的文件只在 `/data` 里要补回；
   `/data` 里已被 `koi-routine` 清掉的视频文件也要在旧目录删掉（这些行已记 `files_purged_at`，之后不会再清，不删就永远留着）：

```bash
sudo rsync -aHAX --delete /data/huahai-iot-admin/farm-media/ /var/lib/huahai-iot-admin/farm-media/
sudo rsync -aHAXn --delete --checksum -i /data/huahai-iot-admin/farm-media/ /var/lib/huahai-iot-admin/farm-media/   # 期望没有输出
```

3. 3 个 env 文件改回 `HUAI_FARM_PRIVATE_STORAGE_ROOT=/var/lib/huahai-iot-admin/farm-media`（或用第 3 步留的 `.bak`）。
4. 只删第 4 步加的 `ReadWritePaths=/data/huahai-iot-admin/farm-media` 和 `RequiresMountsFor=/data/huahai-iot-admin/farm-media` 两行
   （空下来的 `[Unit]` 段头也删），第 4 步改过的旧目录沙箱路径配置用 `.bak` 改回，**不要删整个 drop-in**
   （API 的 `huahai-iot-admin.service.d/91-farm-feature-20261107.conf`，即样例 `huahai-iot-admin-farm.conf`，里还有 `EnvironmentFile=/etc/huahai-iot-admin/farm-api.env`；
   用 `systemctl edit` 新建、只含这一行的 drop-in 可以整个删）。
5. `sudo systemctl daemon-reload` → 只启动第 0 步清单里的服务和 timer（`sudo systemctl start <第 0 步清单>`，原来没在跑的不启动）→ 下载一张照片冒烟。

### 10.23.3 回退 046

小程序回到上一版 → **先把后端（API、各 worker、`koi-routine`）切回不含视频的 release** → 再执行 down
（反过来先执行 down，新代码登记视频、清文件、读鱼详情会因缺列出错）：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/046_koi_fish_video_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 与回退前相同
```

- **库里有任何视频行（`media_kind='VIDEO'`，任一公司，含已作废的）时 down 会拒绝执行并报错**：删列会把视频行变成“没有时长、没有封面的照片”。
  是否删除视频行由用户决定；确需回退时先导出备份、经用户确认后人工处理视频行再执行。视频文件不随回退删除。
- **只回退代码、046 保留**（库里已有视频、down 拒绝执行时就是这种情况）：旧代码不认 `media_kind`，会把视频行当照片列出
  （成长记录里出现打不开的“照片”，还可能被当成鱼列表封面）。建议回退代码前先在小程序里把这些视频作废，作废的旧代码也不再列出。
- down 删两个索引、四个约束、四列（`files_purged_at` 的按列授权随列删除），恢复表注释；不动其他表。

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

## 15. 病原配图与用药建议（2026-11-28）

本次改动让 `GET /api/iot/farm/v1/organizations/{organization_id}/knowledge` 多返回一个 `pathogens` 字段（原有 `items` 等字段不变），并新增一条带登录的图片路由 `GET .../knowledge/pathogen-media/{filename}`（与 `/knowledge` 同为 `iot.knowledge.read` 权限，文件名须在病原目录 `images` 清单或锦鲤病害资料登记的图片里，否则 404）。

1. **无数据库迁移。**
2. **上线前先核对线上 RELEASE-SHA**，把线上已有、本分支没有的提交合入后再打包，避免覆盖别的会话已上线的改动。
3. **nginx 两层（边缘和中继）白名单各加一条**，写在 `/knowledge$` 那行后面（同 `deploy/farm/nginx-farm-route-map.conf.example`）：

   ```nginx
   "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/knowledge/pathogen-media/[a-z0-9-]{1,64}[.]webp$" 1;
   ```

   两层都要 `nginx -t` 通过后再 reload；只加一层时小程序看图会被另一层拦掉。
4. **详细用药开关在电脑后台 → 系统 → 平台开关**（第 15.2 节，迁移 047），**默认关**。打开时接口才返回 `dose` / `course` / `withdrawal` / `not_for` / `notes`；关闭时这五个字段在接口里直接不出现（`indication` 适应证原文始终返回）。由平台超级管理员切换，**立即生效，不用重启**。原来的环境变量 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED` 已不再读取，从 `farm-api.env` 删掉（见 15.2）。
5. **上线顺序**：后端和网页先上，小程序后上（新小程序遇到旧后端时只显示饲料知识）。
6. **回退**：切回旧 release，并在两层 nginx 去掉上面那条白名单，reload 即可；无数据需要清理。

### 15.1 锦鲤病害知识库（2026-11-28）

新增 `GET /api/iot/farm/v1/organizations/{organization_id}/koi/disease-knowledge`：只对锦鲤公司开放（非锦鲤公司 409 `KOI_ONLY`），权限 `iot.knowledge.read`（与 `/knowledge` 相同）；资料文件读不到时 503 `KNOWLEDGE_UNAVAILABLE`。锦鲤资料里登记的图片沿用上面的 `.../knowledge/pathogen-media/{filename}` 路由取。

1. **无数据库迁移**，不加权限码。
2. **nginx 两层（边缘和中继）白名单各加一条**，写在 `/koi/pools$` 那行后面（同 `deploy/farm/nginx-farm-route-map.conf.example`）：

   ```nginx
   "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/koi/disease-knowledge$" 1;
   ```

   两层都要 `nginx -t` 通过后再 reload。
3. **与病原知识库共用同一个开关**：电脑后台 → 系统 → 平台开关里的“详细用药”（第 15.2 节），默认关，立即生效、不用重启。打开时才返回 `dose` / `course` / `not_for` / `notes`；`withdrawal` 在锦鲤接口里任何情况下都不返回。
4. **依赖**：必须与 `claude/pathogen-guide`（第 15 节）一起或之后上线——引用条目、免责声明、禁用药清单和图片路由都取自病原知识库。
5. **上线顺序**：后端先上，小程序后上（新小程序遇到旧后端时知识页显示“暂不可用”）。小程序分支 `claude/mini-koi-disease` 已包含 `claude/mini-pathogen`，上传它会同时带上水产病原知识页（第 15 节对应的小程序页面），上传前确认病原知识库后端已上线。
6. **回退**：切回旧 release，并在两层 nginx 去掉这条白名单，reload 即可；无数据需要清理。

### 15.2 详细用药改为平台后台开关（迁移 047，2026-11-28，已上线 2026-11-28）

“详细用药”（剂量 / 疗程 / 不能用于 / 注意事项，水产还含休药期）从服务器配置文件改为**电脑后台 → 系统 → 平台开关**里的一个全平台开关：
只有平台超级管理员能看、能改（公司管理员、普通后台成员看不到入口，调接口 403 `ROLE_FORBIDDEN`）；**默认关**；
每次切换必须填原因（1–200 字），页面下方显示最近 20 条修改记录（时间、操作人、从开到关 / 从关到开、原因），审计日志 `iot.audit_logs`（`object_type='platform_setting'`）同时留一条；
切换后**立即对全平台生效，不用重启**——农事接口每次请求读一次库（不缓存）。现网农事接口（含小程序接口）内嵌在 `huahai-iot-admin` 进程里（drop-in `huahai-iot-admin-farm.conf` 追加 `farm-api.env`），没有单独的农事 API 进程。
水产 `/knowledge` 的 `pathogens` 与锦鲤 `/koi/disease-knowledge` 共用这一个开关；小程序、大屏按接口的 `detail_enabled` 显示，不用改。
**打开前仍须先确认微信小程序服务类目**（见第 15 节与病原知识库验收 §5）。

- `sql/baseline/next/047_platform_drug_detail_switch.sql`（回退 `rollback/047_platform_drug_detail_switch_down.sql`）：
  新表 `farm.platform_settings`（种子行 `pathogen_drug_detail` = 关，只在缺行时写入，重复执行不覆盖已切换的值）、
  `farm.platform_setting_events`（修改记录，只追加）；读取函数 `farm.pathogen_drug_detail_enabled()`（缺行按关，只授 `huahai_farm_runtime`，
  运行账号对两张新表没有任何权限）；后台函数 `admin_rpc.get_platform_settings()` / `admin_rpc.set_platform_setting(…)`（只授 `huahai_admin_login`）。
  两张新表不开行级安全、不进 `runtime.py` 表清单；不涉及历史投影函数指纹契约；可重复执行。
- 后台接口：`GET /api/iot/admin/v1/platform-settings`、`PUT /api/iot/admin/v1/platform-settings/pathogen-drug-detail`
  （请求体 `{"enabled", "expected_version", "reason"}`，要 CSRF 与 `Idempotency-Key`；版本不对 409 `VERSION_CONFLICT`，值没变 409 `SETTING_UNCHANGED`）。

**上线顺序：先执行 047，再切代码。** 新代码的农事启动检查（`runtime.py` 启动必需函数清单）要求有 `farm.pathogen_drug_detail_enabled()`，
缺了启动即失败（`FARM_IOT_READ_CONTRACT_REQUIRED`）。这项检查在 `build_farm_service` 里对每个任务都跑，所以**没执行 047 时下面这些单元全部起不来**：

- `huahai-iot-admin.service`：后台 API，内嵌农事接口和小程序接口（`huahai-iot-admin-farm.conf`）；
- 走 `huahai_iot_farm.runtime_tasks` 的任务单元：`huahai-farm-evaluate`、`huahai-farm-notifications`、`huahai-farm-weather` / `huahai-farm-weather@*`、
  `huahai-farm-quality-reports` / `huahai-farm-quality-reports@*`、`huahai-farm-lab-documents` / `huahai-farm-lab-documents@*`、`huahai-farm-pond-map`、`huahai-farm-koi-routine`、`huahai-farm-kb-recognition`（第 17 节）；
- `huahai-farm-market-export`（农贸市场导出，同样调用 `build_farm_service`）。

这些单元都是 `Restart=on-failure`，起不来会每 5 秒反复重启（崩溃循环）；其中 `huahai-farm-evaluate` / `huahai-farm-notifications` 停摆意味着**塘口预警不再产生、不再发出**。
**重启以上任何一个单元之前**，先以 huahai_owner 执行下面这条，必须返回 `t`，否则不要重启：

```sql
SELECT to_regprocedure('farm.pathogen_drug_detail_enabled()') IS NOT NULL
   AND has_function_privilege('huahai_farm_runtime','farm.pathogen_drug_detail_enabled()','EXECUTE');
```

旧代码不碰这些对象，所以 047 可以提前任意时间执行。**测试库、演练库也一样：用新代码启动之前先在该库执行 047。**

**发布分支**：release 必须从已合入本分支（`claude/koi-disease`）的集成分支切出。`claude/ai-water-analysis` 基于 `236a15e`，也改了 `src/huahai_iot_farm/api.py`；
直接用它打包会悄悄退回读已删除的环境变量（剂量永远不显示、平台开关页消失）——先把它和本分支合并，再打包。

1. 执行（以 huahai_owner 或超级用户；前后各核一次历史契约，两次结果必须相同）：

   ```bash
   psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行前，记下结果
   PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/047_platform_drug_detail_switch.sql
   psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 执行后，与执行前相同
   ```

   第一次执行会打印一条 `NOTICE: trigger "platform_setting_events_append_only" … does not exist, skipping`，正常。执行后核对：

   ```sql
   SELECT setting_key, enabled, version FROM farm.platform_settings;                 -- 期望 pathogen_drug_detail | f | 1
   SELECT pg_get_userbyid(proowner), prosecdef, proacl FROM pg_proc
    WHERE oid = 'farm.pathogen_drug_detail_enabled()'::regprocedure;
   -- 期望 huahai_owner | t | {huahai_owner=X/…, huahai_farm_runtime=X/…}，没有 PUBLIC（=X）
   SELECT has_function_privilege('huahai_farm_runtime', 'farm.pathogen_drug_detail_enabled()', 'EXECUTE'),   -- 期望 t
          has_table_privilege('huahai_farm_runtime', 'farm.platform_settings', 'SELECT'),                      -- 期望 f
          has_function_privilege('huahai_admin_login',
            'admin_rpc.set_platform_setting(text,boolean,bigint,text,jsonb)', 'EXECUTE');                      -- 期望 t
   ```

2. **`farm-api.env` 删掉 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED` 这一行**（新代码不再读取，留着只会误导）。
   注意：如果线上原来设了 `true`，切到新代码后开关是**关**的（047 种子行默认关）；要保持打开，上线后由平台超级管理员到平台开关页打开（先确认服务类目）。
3. **后台 nginx 白名单（`$huahai_admin_route_allowed`，边缘与 IoT 两台都要加）**，已写进 `deploy/nginx-admin-route-map.conf.example`，
   同步到两台现网 map 并 `nginx -t && nginx -s reload`：

   ```nginx
       "~^GET:/api/iot/admin/v1/platform-settings$" 1;
       "~^PUT:/api/iot/admin/v1/platform-settings/pathogen-drug-detail$" 1;
   ```

   只加一层时平台开关页读写会被另一层拦掉。农事侧没有新路由。
4. **切代码**：API 与 admin-web 静态资源一起切（admin-web 里才有“平台开关”页；只切 API 时开关仍可用接口切换，但页面没有入口）。
5. **上线后核对**：平台超级管理员打开电脑后台 → 系统 → 平台开关，看到“详细用药 · 当前：已关闭”、修改记录为空；
   公司管理员账号侧栏没有“平台开关”。需要打开时填原因切换，小程序病原知识 / 锦鲤病害知识刷新即带剂量。

**回退：先回代码，再回 047。**

- 先把 API（和 admin-web）切回不含 047 调用的 release，并去掉两台 nginx 上那两行白名单、reload。
  旧代码读环境变量：要保持打开，回退时在 `farm-api.env` 重新写 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED=true` 并重启；不写即为关。
- 再执行 down：

  ```bash
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/047_platform_drug_detail_switch_down.sql
  psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok()"      # 与回退前相同
  ```

  down 会删掉开关当前值和全部修改记录（审计日志里的切换记录保留）；之后再执行 047，开关回到默认关、修改记录为空。
  down 开头有顺序检查：若 047 之外还有数据库函数引用平台开关，拒绝回退（先回退引入它们的迁移）。
- 反过来先 down（新代码还在跑）：农事接口读开关出错，按**关闭**处理（照常 200，不带剂量，日志警告“详细用药开关读取失败，按关闭处理”），
  平台开关页读写报错；新代码进程一旦重启，启动检查失败、起不来。所以一定先回代码。

### 15.3 五个品种病虫害知识库（2026-12-02，已上线 2026-12-03）

新增两条只读接口，权限 `iot.knowledge.read`（与 `/knowledge` 相同，不加权限码），不限公司类型：

- `GET /api/iot/farm/v1/organizations/{organization_id}/knowledge/species`：品种列表（鱼类通用、罗非鱼、荔枝、龙眼、圣女果、沉香）与 `detail_enabled`。
- `GET .../knowledge/species/{key}`：`key` 只接受 `tilapia` / `lychee` / `longan` / `cherry_tomato` / `agarwood`，其余（含 `fish`）404 `RESOURCE_NOT_FOUND`；
  资料文件 `crop_pest_knowledge.json` / `tilapia_disease_knowledge.json` 读不到或损坏时 503 `KNOWLEDGE_UNAVAILABLE`，原有 `/knowledge`、病原和锦鲤图片不受影响。
  作物与罗非鱼的图片沿用第 15 节的 `.../knowledge/pathogen-media/{filename}` 路由（文件名前缀 `crop-` / `tilapia-`），不用另加白名单。

1. **无数据库迁移**，不加权限码。
2. **上线前先核对线上 RELEASE-SHA**，把线上已有、本分支没有的提交合入后再打包，避免覆盖别的会话已上线的改动（本分支基于 `79ce538`）。
3. **nginx 两层（边缘和中继）白名单各加两条**，写在 `/knowledge/pathogen-media/` 那行后面（同 `deploy/farm/nginx-farm-route-map.conf.example`）：

   ```nginx
   "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/knowledge/species$" 1;
   "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/knowledge/species/[a-z_]{1,32}$" 1;
   ```

   两层都要 `nginx -t` 通过后再 reload；只加一层时小程序选品种会被另一层拦掉。
4. **详细用药沿用第 15.2 节的平台开关**：关时作物药不返回 `dose` / `method` / `phi` / `max_uses` / `notes`，罗非鱼药不返回 `dose` / `course` / `withdrawal` / `not_for` / `notes`。沉香“林木”大类登记药的 `warning` 提醒不受开关控制，始终返回。
5. **依赖**：必须与第 15 节病原知识库、第 15.2 节开关（迁移 047）一起或之后上线（罗非鱼引用条目、免责声明、禁用药清单和图片路由都取自病原知识库）。
6. **上线顺序**：后端先上；再**重新打包后台网页**（admin-web 静态资源；大屏把资料 JSON 打进网页包，不重新打包大屏看不到品种）；最后**上传小程序**（分支 `claude/mini-species-knowledge`，上传 / 提审要用户点头）。新小程序遇到旧后端（`/knowledge/species` 返回 404）时不显示品种选择，页面与现在一样。
7. **回退**：切回旧 release，并在两层 nginx 去掉上面两条白名单，reload 即可；后台网页、小程序回到上一版；无数据需要清理。

## 16. 保险公司查看授权第 1 期（迁移 070–073，2026-11-29，已上线 2026-11-30）

> **2026-11-29 与资料分类（062）合并发布时，按统一清单 `docs/plans/RELEASE_20261129_INSURER_DOCS_RUNBOOK.md` 执行**（062 → 070 → … → 077、换代码、nginx、网页、小程序、回退顺序与前置条件都以它为准）；本节下面各期的说明是它的依据。

平台后台“保险公司”页（只平台超级管理员）：建保险公司、加人、按公司授权（整个基地 / 指定的塘、九类数据、起止日期）、收回；
农事侧给保险人员三个只读接口（身份级会话）。设计 `docs/plans/INSURER_ACCESS_DESIGN_20261128.md`，
计划 `docs/plans/INSURER_ACCESS_PHASE1_PLAN_20261129.md`，验收 `docs/plans/INSURER_ACCESS_PHASE1_ACCEPTANCE_20261129.md`。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `070_insurers.sql` | 五张平台级表 `farm.insurers` / `insurer_members` / `insurer_grants` / `insurer_grant_stations` / `insurer_grant_units`；`admin_rpc.insurer_*` 平台管理函数（只授 `huahai_admin_login`）；内部函数 `farm.insurer_grant_unit_rows`、`farm.person_is_active_insurer` | `rollback/070_insurers_down.sql`（**删表，丢掉全部保险公司、人员和授权**；审计日志保留） |
| `071_insurer_phone_exclusive.sql` | 养殖公司与保险公司手机号互斥：改写 5 个加人 / 认领函数，另改写解绑微信、改姓名 / 手机号 2 个函数（保险人员只由平台处理），`farm.company_memberships` 加触发器 `guard_insurer_membership` | `rollback/071_insurer_phone_exclusive_down.sql` |
| `072_insurer_read_access.sql` | `farm.current_insurer()`、`farm.insurer_visible_units()`、`farm.insurer_can_read_unit(uuid)`；`farm.can_read_unit` 末尾加保险查看一支（**会让历史投影契约失配**） | `rollback/072_insurer_read_access_down.sql` |
| `073_history_contract_reapprove_insurer.sql` | 重新批准 `can_read_unit` 新指纹 `8bc099a9557a88b46fb7f6e8a30b999c`，契约哈希保持不变（已建历史不重建） | `rollback/073_history_contract_reapprove_insurer_down.sql` |

全部可重复执行，不改已有数据（070 只建新表）。

### 16.1 上线前闸门（必须先过）

- **072、073 未在生产备份演练库上演练通过前，不得在生产执行。** 本机演练（2026-11-29，生产备份恢复出的演练库）结果见验收文档“演练库验证”：
  执行 / 回退 / 重执行三轮，`farm._history_contract_ok()` 始终为 `t`、`farm._history_contract_hash()` 始终为
  `39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1`。上线当天备份若晚于演练所用备份且中间改过 `can_read_unit` 相关函数，要重新演练。
- **先核对线上提交号并合并。** 演练时线上是 `a667005`（`farm-20261129-screen`，晚于本分支基线 `514fe78`）。打包前先 `git merge` 线上当前提交，
  不能用本分支直接覆盖别的会话已经上线的版本。

### 16.2 执行顺序：070 → 071 → 072 → 073 → 换代码

**数据库先于代码。** 新代码的 `/api/iot/farm/v1/me` 每次都调 `farm.current_insurer()`（072）：072 没执行就换代码，**所有人的 `/me` 报 500**（小程序、电脑后台农事页都进不去）。
旧代码不碰这些对象，所以 070–073 可以提前执行。

```bash
# 以 huahai_owner 执行；每步前后核对历史契约
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 期望 t | 39d7a31c…f8b1
for f in 070_insurers 071_insurer_phone_exclusive 072_insurer_read_access 073_history_contract_reapprove_insurer; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 必须仍是 t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"
# 期望 8bc099a9557a88b46fb7f6e8a30b999c
```

- 072 与 073 之间契约短暂失配，历史索引进程会因 `CONTRACT_MISMATCH` 自停，073 执行后恢复（同 023 → 024）。两条要紧接着执行。
- **073 之后立刻断言 `farm._history_contract_ok()` 为 `t`。** 不为 `t`（例如生产上 `can_read_unit` 的指纹与 073 写的 X 不同，073 会中止并报错）：
  立即按 16.4 回退 073、072，不要换代码；拿演练库重算 X、更新 073 后重新演练。
- 071 第一次执行会打印 `NOTICE: trigger "guard_insurer_membership" … does not exist, skipping`，正常。重复执行时 070 打印若干 `already exists, skipping`、073 打印 `073: history contract already intact, nothing to do`，也正常。

执行后核对（以 huahai_owner）：

```sql
SELECT has_function_privilege('huahai_farm_runtime','farm.current_insurer()','EXECUTE'),          -- t
       has_function_privilege('huahai_admin_login','admin_rpc.insurer_list()','EXECUTE'),          -- t
       has_table_privilege('huahai_farm_runtime','farm.insurers','SELECT'),                       -- f
       has_function_privilege('public','admin_rpc.insurer_list()','EXECUTE');                     -- f
SELECT count(*) FROM pg_trigger WHERE tgname='guard_insurer_membership';                          -- 1
```

### 16.3 nginx 两处放行

两份示例都已写好，同步到现网 map 后 `nginx -t && nginx -s reload`：

1. **后台**（`$huahai_admin_route_allowed`，`deploy/nginx-admin-route-map.conf.example`，**边缘与 IoT 两台都要加**）：
   `/api/iot/admin/v1/insurers…` 共 13 条（catalog、grant-options、列表 / 新建 / 修改、人员三条、授权四条、unit-matrix）。只加一层时页面会被另一层拦掉。
2. **农事**（`deploy/farm/nginx-farm-route-map.conf.example`，**edge 与 relay 两层各加一次**，照其它农事路由的做法放进两层 `nginx-farm-route-map` 的**第一个** map `$huahai_farm_route_allowed`；不要放进 `$huahai_farm_admin_route_allowed`）：`GET /api/iot/farm/v1/insurer/me`、`/insurer/units`、`/insurer/units/{uuid}` 三条。少加一层或放错 map 都是 404；两层分别 `nginx -t` 后 reload，未登录探测这三条应得 401/403，不能是 404。

### 16.4 换代码与上线后核对

- API 与 admin-web 静态资源一起切（“保险公司”菜单在 admin-web 里）。
- 平台超管：电脑后台侧栏有“保险公司”；公司管理员没有，直接调 `GET /api/iot/admin/v1/insurers` 返回 403 `ROLE_FORBIDDEN`。
- 普通养殖账号 `GET /api/iot/farm/v1/me` 照常 200、`insurer` 为 `null`。

### 16.5 回退：先回代码，再按 073 → 072 → 071 → 070 回库

**074（第 2 期，见 16.6）已执行时，先按 16.6 回退 074，再执行下面的循环**（073 的回退文件本身不检查 074）。

```bash
# 先切回不含保险代码的 release，去掉两处 nginx 放行并 reload；再：
for f in 073_history_contract_reapprove_insurer 072_insurer_read_access 071_insurer_phone_exclusive 070_insurers; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/${f}_down.sql || break
done
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"
# 期望回到 fdbf62fee8e95e2250e68515e2652b14
```

- 顺序不能乱：每个回退文件开头都有守卫，上层迁移还在时拒绝执行；073 回退后到 072 回退前契约会短暂失配，属预期。
- 只想下线功能、保留数据：回代码 + 回 073、072 即可（保险人员从此读不到任何东西），070、071 可以留着。
- **070 的回退会删掉全部保险公司、人员和授权**，非必要不执行。为保险人员建的 `farm.business_users` 行不删。
- 反过来先回库（新代码还在跑）：072 一回退，新代码的 `/me` 全部 500。所以一定先回代码。

### 16.6 第 2 期：迁移 074、九类数据接口与小程序保险分包（2026-11-29，已上线 2026-11-30；小程序仅开发版）

农事侧给保险人员补齐九类数据的只读接口（共 17 条 `/insurer/…`，含首页、跨公司预警、文件凭据与下载）；后台“保险公司 → 人员”加“解除微信绑定”；
小程序新增保险分包 `insurer/`（登录后按 `/me` 的 `insurer` 分流）。计划 `docs/plans/INSURER_ACCESS_PHASE2_PLAN_20261129.md`，
验收 `docs/plans/INSURER_ACCESS_PHASE2_ACCEPTANCE_20261129.md`。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `074_insurer_phase2.sql` | 改写 `farm.insurer_can_read_unit`（改成定点查，语义同 072）；`admin_rpc.insurer_member_update` 停用时作废这个人的小程序会话和成员影子账号的电脑会话；`admin_rpc.insurer_member_add` 加人后撤回他在各养殖公司待处理的加入申请；新函数 `admin_rpc.insurer_member_unbind_wechat(uuid, jsonb)`（只授 `huahai_admin_login`）和三个内部辅助 `farm.insurer_person_*` | `rollback/074_insurer_phase2_down.sql`（还原三个函数、删新函数；**不恢复**已作废的会话、已删的微信身份、已撤回的申请） |

只改函数、不改表结构和数据，可重复执行。**不改 `farm.can_read_unit`、不碰历史投影契约**（`insurer_can_read_unit` 不在契约函数表里）。

**上线前闸门**：074 先在生产备份演练库（55859）上执行、回退、再执行各一遍，前后都核对 `farm._history_contract_ok()` 为 `t`、哈希不变；要用户授权后才在生产执行。

**执行顺序：070 → 071 → 072 → 073 → 074 → 换代码（API 与 admin-web）→ 小程序上传。**

```bash
# 以 huahai_owner；在 16.2 的 073 之后执行
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/074_insurer_phase2.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 必须仍是 t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)','EXECUTE'), has_function_privilege('public','admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)','EXECUTE')"
# 期望 t | f
```

- 074 要在换代码之前：新代码的后台“解除微信绑定”直接调 074 的新函数，074 没执行时这个按钮报 500；停用保险人员不作废旧会话（第 1 期行为）。其余接口不依赖 074。
- **nginx（两层都要加，少一层就 404）**：
  1. 后台：`deploy/nginx-admin-route-map.conf.example` 第 152 行 `POST …/insurers/{id}/members/{id}/unbind-wechat`（与 16.3 的 13 条同在 `$huahai_admin_route_allowed`，**边缘与 IoT 两台都要加**；第 1 期的 13 条加这一条共 14 条）。
  2. 农事：`deploy/farm/nginx-farm-route-map.conf.example` 第 19–32 行新增 14 条（`/insurer/home`、读数 / 曲线 / 设备、跨公司与单塘预警及详情、AI、养殖记录、照片、报告和资料、天气、文件凭据 `POST …/media/{uuid}/access`、下载 `GET /insurer/media/{uuid}/download`），连同 16.3 的 3 条共 17 条。**edge 与 relay 两层**都放进第一个 map `$huahai_farm_route_allowed`。未登录探测应得 401/403，不能是 404。
- 文件下载走 `/insurer/media/{asset_id}/download`，凭据在请求头 `X-Farm-Media-Grant`；relay / edge 不要剥掉这个头，也不要缓存响应（后端已回 `Cache-Control: private, no-store`）。
- **小程序在后端上线之后再上传。** 旧版小程序遇到保险人员会停在“我的公司”页，不报错，所以后端可以先上。上传、设体验版、提审、发布都要用户单独授权；上传前提交并打 `v<版本号>` 标签，并在微信开发者工具或真机上走查一遍。

上线后核对：
- 保险人员冷启动小程序直接进保险首页（不经过“我的公司”）；`GET /api/iot/farm/v1/insurer/home` 200。
- 养殖公司的人 `GET /api/iot/farm/v1/insurer/home` 404、`/insurer/units` 200 且 `groups=[]`；小程序照常进“我的公司”。
- 后台对一个保险人员点“解除微信绑定”后，他的人员行显示“还没登录过”；停用保险人员后他的旧小程序会话立即 401。

**回退：先回小程序（撤回体验版 / 回滚线上版本）和代码，再回 074，之后才能按 16.5 回 073 → 072 → 071 → 070。**

```bash
# 先切回不含第 2 期代码的 release，去掉本节新增的 nginx 放行并 reload；再：
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/074_insurer_phase2_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
```

- 074 回退只还原函数，第 1 期代码在回退后照常工作；只回 074 不回 070–073 也可以。
- 回退前已经作废的会话、删掉的微信身份不恢复（这些人重新登录即可）。
- 16.5 的整体回退顺序相应变为：074 → 073 → 072 → 071 → 070。

### 16.7 第 3 期：迁移 075、保险大屏、保险人员扫码登录、平台预览（2026-11-29，已上线 2026-11-30）

保险人员用小程序扫码登录电脑，落在 admin-web 的 `/screens/insurer`（保险大屏），这种电脑账号只能调 `/api/iot/farm/v1/insurer/…`，
其他后台和农事接口一律 403 `INSURER_SCREEN_ONLY`；平台超管在“保险公司”页点“预览大屏”，全部 `/insurer/…` 接口带 `as_insurer`
按这家保险公司此刻的授权返回（别人带这个参数 404）。农事侧新增一条接口 `GET /insurer/stations/{station_id}/geometries`。
计划 `docs/plans/INSURER_ACCESS_PHASE3_PLAN_20261129.md`，验收 `docs/plans/INSURER_ACCESS_PHASE3_ACCEPTANCE_20261129.md`。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `075_insurer_screen.sql` | 新表 `iam.insurer_screen_accounts`（保险专用电脑账号登记）；新函数 `iam.qr_login_scanner_allowed`、`admin_rpc.ensure_insurer_shadow_account`、`admin_rpc.insurer_screen_identity`（这两个只授 `huahai_admin_login`）、`farm.insurer_preview`（只授 `huahai_farm_runtime`）；改写 017 的 `farm.qr_login_scan` / `farm.qr_login_confirm` / `admin_rpc.qr_login_poll`（保险在用人员也能扫码，poll 的 CONFIRMED 另返回 `insurer`）、015 的 `admin_rpc.ensure_member_shadow_account`（末尾清掉已转回养殖公司成员的人的保险电脑账号登记）、074 的 `farm.insurer_can_read_unit`（平台预览一支再要求 `farm.admin_id` 不为空） | `rollback/075_insurer_screen_down.sql`（还原 017、015、074 的原文，删新函数和新表；**会停用全部保险电脑账号**，见下） |

可重复执行。**不改 `farm.can_read_unit`、不碰历史投影契约**（改写的函数都不在契约清单里）。

**上线前闸门（要用户授权）**：075 在生产备份演练库（55859）上执行、回退、再执行各一遍，前后都核对 `farm._history_contract_ok()` 为 `t`、哈希不变；
并在演练库上实测一次“现有养殖公司成员扫码登录”仍然成功（075 改了扫码的三个函数）。

**执行顺序：070 → … → 074 → 075 → 换代码（API 与 admin-web）→ 小程序上传。** 075 必须在 074 之后、换代码之前。

```bash
# 以 huahai_owner；在 16.6 的 074 之后执行
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/075_insurer_screen.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 必须仍是 t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_screen_identity(uuid)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.insurer_preview(uuid)','EXECUTE'), has_function_privilege('public','farm.insurer_preview(uuid)','EXECUTE')"
# 期望 t | t | f
```

- **新代码的后台启动时检查 `admin_rpc.insurer_screen_identity` 是否存在，075 没执行后台起不来**（`INSURER_SCREEN_MIGRATION_REQUIRED`）。所以 075 一定在换代码之前。
- **nginx（农事，edge 与 relay 两层都要加，少一层就 404）**：`deploy/farm/nginx-farm-route-map.conf.example` 第 33 行
  `GET /api/iot/farm/v1/insurer/stations/{uuid}/geometries`，放进第一个 map `$huahai_farm_route_allowed`（连同 16.3、16.6 共 18 条 `/insurer/`）。
  `as_insurer` 是查询参数，map 按 `$uri` 判断，不用另加规则。后台 nginx 本期不新增接口（扫码登录接口沿用已有的）；`/screens/insurer` 是 admin-web 的前端路径。
- **小程序在后端上线之后再上传**（本期小程序：保险“我的”页加“扫码登录大屏”，扫码确认页认保险人员、确认或取消后回保险“我的”页）。旧版小程序的保险分包没有扫码入口，后端先上不影响它。上传、设体验版、提审、发布都要用户单独授权。

上线后核对：
- 保险人员用小程序扫电脑上的二维码 → 浏览器进 `/screens/insurer`，顶栏是保险公司名称；地址栏改成 `/organizations` 等仍回到保险大屏，直接请求后台其他接口 403 `INSURER_SCREEN_ONLY`。
- 养殖公司的人扫码登录照旧进原来的后台或大屏。
- 平台超管在“保险公司”页点“预览大屏”，新标签页看到的范围与这家保险公司的人一致，有“预览”提示；非平台超管带 `as_insurer` 请求任何 `/insurer/…` 接口 404。

**回退：075 必须连代码一起回退——先切回不含第 3 期代码的 release（并去掉本节的 nginx 放行、reload），再回 075；之后才能按 16.6 回 074。**
反过来（新代码还在跑就回 075）：每个已登录的后台请求都要调 `admin_rpc.insurer_screen_identity`，回退后全部报错；后台重启时启动检查也不过。

```bash
# 先切回不含第 3 期代码的 release；再：
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/075_insurer_screen_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT to_regclass('iam.insurer_screen_accounts'), to_regprocedure('farm.insurer_preview(uuid)')"   # 两个都空
```

- **075 回退会停用全部保险电脑账号**：删表之前把登记过的每个电脑账号改成 `DISABLED`，并作废它们的全部电脑会话（否则回退后它们会变成带 VIEWER 角色、能用短信登录后台的普通“无公司范围账号”）。账号行、角色、手机号身份保留不删。重新执行 075 后这些账号仍是停用的，**重新扫码也不会新建账号**：`admin_rpc.ensure_insurer_shadow_account` 看到这个人已关联（`linked_admin_user_id` 不为空）但账号已停用就返回空，扫码登录被拒。恢复办法见下面“回退 075 后再执行 075：恢复保险电脑账号”。
- 075 回退有顺序守卫：074 已回退时拒绝执行（报“075 回退被拒绝”）；074 回退在 075 或 076 还在时拒绝执行（报“074 回退被拒绝”）。

**回退 075 后再执行 075：恢复保险电脑账号**（以 huahai_owner；表在回退时已删，所以要在回退**之前**先存下登记名单）：

```bash
# 1) 回退 075 之前：存下登记名单（不含手机号，只有两列编号）
psql -X -d huahai_iot -Atc "COPY (SELECT admin_user_id, user_id FROM iam.insurer_screen_accounts) TO STDOUT WITH CSV" \
  > /root/insurer_screen_accounts_$(date +%Y%m%d%H%M).csv
# 2) 回退 075 …（上面的步骤）… 再执行 075（16.7 开头的步骤）
# 3) 按名单恢复：先登记、再改回 ACTIVE（顺序不能反，否则账号会短暂成为普通“无公司范围账号”）；
#    只恢复“人仍是保险在用人员、关联没变、仍是替身账号”的，其余保持停用
psql -X -v ON_ERROR_STOP=1 -d huahai_iot <<'SQL'
BEGIN;
CREATE TEMP TABLE saved(admin_user_id uuid, user_id uuid) ON COMMIT DROP;
\copy saved FROM '/root/insurer_screen_accounts_<时间>.csv' WITH CSV
INSERT INTO iam.insurer_screen_accounts(admin_user_id, user_id)
SELECT s.admin_user_id, s.user_id FROM saved s
JOIN farm.business_users b ON b.user_id = s.user_id
WHERE b.status = 'ACTIVE' AND b.linked_admin_user_id = s.admin_user_id
  AND farm.person_is_active_insurer(s.user_id) AND iam.is_member_shadow_account(s.admin_user_id)
ON CONFLICT (user_id) DO UPDATE SET admin_user_id = EXCLUDED.admin_user_id;
UPDATE iam.admin_users u SET status = 'ACTIVE'
FROM iam.insurer_screen_accounts a JOIN saved s ON s.admin_user_id = a.admin_user_id
WHERE u.user_id = a.admin_user_id AND u.status = 'DISABLED';
COMMIT;
SQL
```

- 回退前没存名单时，用下面的查询列出候选（在用保险人员、关联的替身账号是 `DISABLED`），**和平台逐个核对**（回退前就被平台停用的账号也会列出来，分不出来），
  把确认要恢复的写进同样两列的 CSV，再按第 3 步恢复：
  `SELECT b.linked_admin_user_id, b.user_id FROM farm.business_users b JOIN iam.admin_users u ON u.user_id = b.linked_admin_user_id WHERE b.status = 'ACTIVE' AND u.status = 'DISABLED' AND farm.person_is_active_insurer(b.user_id) AND iam.is_member_shadow_account(b.linked_admin_user_id);`
- 恢复后这些人的旧电脑会话仍是作废的，要重新扫码登录一次；之后核对 `admin_rpc.insurer_screen_identity` 对恢复的账号不为空。
- 以上已在本地测试库验证：回退 075 → 再执行 075 后扫码返回空；按名单恢复后扫码返回原账号、状态 `ACTIVE`。
- 回退后扫码又只认养殖公司在用成员；保险人员扫码会得到“请先在小程序里加入公司”。
- 16.5 的整体回退顺序相应变为：075 → 074 → 073 → 072 → 071 → 070。

### 16.8 第 4 期：迁移 076、给保险公司的人发预警提醒（2026-11-29，已上线 2026-11-30）

被授权的塘出水质预警、升级为严重、恢复正常时，对这口塘开了“预警”的保险公司在用人员收到微信提醒（服务号模板消息、小程序订阅消息），
点开进小程序的保险预警详情；保险人员在小程序“我的”页绑定服务号、开关提醒、增加小程序提醒次数；后台“保险公司 → 人员”多显示“预警提醒”一列。
养殖公司一侧（发送记录、处理过程、预警设置页、短信计数）不因保险接收人多出任何一行。
计划 `docs/plans/INSURER_ACCESS_PHASE4_PLAN_20261129.md`，验收 `docs/plans/INSURER_ACCESS_PHASE4_ACCEPTANCE_20261129.md`。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `076_insurer_alert_push.sql` | 三张平台级新表 `farm.insurer_channel_bindings` / `insurer_alert_subscriptions` / `insurer_alert_deliveries`（属主 `huahai_owner`，运行账号无直接权限）；保险人员自用的 5 个函数、通知进程用的 4 个函数（只授 `huahai_farm_runtime`）；改写 042 的 `farm.runtime_task_scopes`（`notifications` 分支多一支“有到期的保险发送记录”）、070 的 `admin_rpc.insurer_member_list`（多 `alert_push`、`oa_bound`）、074 的 `admin_rpc.insurer_member_unbind_wechat`（解除微信绑定时一并删服务号绑定、作废这个人的保险电脑会话） | `rollback/076_insurer_alert_push_down.sql`（还原 042、070、074 的原文，删新函数和三张表；**会丢掉保险人员的服务号绑定、小程序订阅额度和全部保险发送记录**） |

可重复执行。**不改 `farm.can_read_unit`、不碰历史投影契约**（`runtime_task_scopes` 不在契约清单里，已核对 150 / 024 / 073）。

**上线前闸门（要用户授权）**：076 在生产备份演练库（55859）上执行、回退、再执行各一遍，前后都核对 `farm._history_contract_ok()` 为 `t`、哈希不变；
并核对 `farm.runtime_task_scopes('notifications', …)` 对现有公司的结果在执行前后不变（没有保险发送记录时这一支恒为假）。

**执行顺序：070 → … → 074 → 075 → 076 → 换代码（API、全部 farm worker、admin-web）→ 小程序上传。** 076 排在 075 之后（它改写 074 的函数，必须在 074 之后；不依赖 075 的内容）、换代码之前。

```bash
# 以 huahai_owner；在 16.7 的 075 之后执行
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/076_insurer_alert_push.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 必须仍是 t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_farm_runtime','farm.insurer_alert_reserve(uuid,text,text,text)','EXECUTE'), has_function_privilege('public','farm.insurer_alert_reserve(uuid,text,text,text)','EXECUTE'), has_table_privilege('huahai_farm_runtime','farm.insurer_alert_deliveries','SELECT')"
# 期望 t | f | f
```

- **076 必须先于代码执行**：新代码的通知规划（`alert_delivery._plan_log` → `insurer_notify.plan_log`）每条处理记录都调 076 的 `farm.insurer_alert_enqueue`，
  `notify_once` 每轮还调 `insurer_alert_due` / `reserve` / `finish`。076 没执行时养殖公司的提醒照发（保险这一步在保存点里、出错只记 warning），
  但这段时间的保险提醒**全部丢掉、事后不会补**，小程序“我的”页的提醒设置和后台人员表报错。
- **通知进程要随后端一起重启**：保险提醒由 `huahai-farm-notifications` 发，只重启 API（`huahai-iot-admin`）不会发任何保险提醒；
  照 16.7 / §10 的写法把 API 和全部 farm worker（至少 evaluate、notifications）切到同一个新 release 再重启，用 `/proc/<主进程>/cwd` 确认。
  服务号、小程序订阅模板沿用现有配置（`farm-api.env`、`farm-notifications.env` 不新增变量）；某个通道没配置时对应提醒记 `SKIPPED` / `NOT_CONFIGURED`，不重试。
- **nginx（农事，edge 与 relay 两层都要加，少一层就 404）**，共 5 条：
  1. `deploy/nginx/farm-alerts-v2-routes.conf` 第 17–18 行：`GET /api/iot/farm/v1/insurer/me/alert-channels`、`POST /api/iot/farm/v1/insurer/me/alert-subscriptions`。
  2. `deploy/nginx/farm-oa-binding-routes.conf` 第 10–11 行：`POST /api/iot/farm/v1/insurer/me/alert-channels/wechat-oa/bind-token`、`DELETE /api/iot/farm/v1/insurer/me/alert-channels/wechat-oa`。
  3. 主表 `deploy/farm/nginx-farm-route-map.conf.example` 第 35 行（第 34 行是注释）：`PATCH /api/iot/farm/v1/insurer/me`（第一个 map `$huahai_farm_route_allowed`）。
  绑定页 `GET /oa/bind`、回调 `GET /oa/callback` 沿用已有放行（按令牌种类分两路），不用新加。后台 nginx 本期不新增接口（人员列表沿用已有路由）。
  未登录探测应得 401/403，不能是 404。
- **小程序在后端上线之后再上传**（本期小程序：保险“我的”页的预警提醒设置；提醒点开 `pages/aiDetection/index?insurer=1…` 进保险预警详情，没登录时登录后回到那条预警）。
  服务号绑定页在小程序里用 web-view 打开，域名已是小程序业务域名（现有绑定在用），不用新配。上传、设体验版、提审、发布都要用户单独授权。

上线后核对：
- **先用平台自己的测试手机号建一个保险人员、授权一口演练塘（含“预警”），在小程序“我的”页绑定服务号、增加提醒次数，让这口塘真出一次水质预警，
  确认服务号和小程序订阅各收到一条、能点开进保险预警详情、内容没有阈值和人名；确认通过后再给真实的保险公司开。**
- 同一条预警在养殖公司的小程序和后台预警详情里，通知名单和处理过程里没有这个测试保险人员；预警设置页的接收人里也没有。
- 后台人员表“预警提醒”一列与这个人的实际状态一致。
- 保险人员在小程序“我的”页**解除服务号绑定成功**（`DELETE /api/iot/farm/v1/insurer/me/alert-channels/wechat-oa`，edge 与 relay 两层都要通）。
  注意：示例 `deploy/farm/nginx-farm-edge.locations.conf.example` 第 82 行（relay 第 88 行）的 `limit_except GET POST PUT PATCH` 不含 DELETE，
  这是原有问题（养殖公司服务号解绑同样是 DELETE）；上线时核对线上配置已放行 DELETE，否则解绑得 405/403。
- 平台在“保险公司 → 人员”给这个测试保险人员“解除微信绑定”后，他之前扫码登录的保险大屏退回登录页（电脑会话已作废）。

**回退：先回小程序和代码（API 与全部 farm worker 一起切回不含第 4 期代码的 release，并去掉本节 5 条 nginx 放行、reload），再回 076；之后才能按 16.7 回 075。**
反过来（新代码还在跑就回 076）：通知规划每条都报 warning、保险提醒全丢，“我的”页提醒设置报错。

```bash
# 先切回不含第 4 期代码的 release；再：
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/076_insurer_alert_push_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT to_regclass('farm.insurer_alert_deliveries'), to_regprocedure('farm.insurer_alert_reserve(uuid,text,text,text)')"   # 两个都空
```

- 076 正向执行先核 074 已执行（`farm.insurer_person_unbind_wechat` 不在就报“076 被拒绝：074 尚未执行”）。
- 076 回退删三张表：保险人员的服务号绑定、订阅额度、发送记录都没了；再执行 076 后要重新绑定服务号、重新增加提醒次数。`farm.insurer_members.alert_push` 是 070 的列，不动。
- 16.5 的整体回退顺序相应变为：076 → 075 → 074 → 073 → 072 → 071 → 070。

### 16.9 第 5 期：迁移 077、保险公司的大屏幕账号、到期提醒、保险公司停用即退出（2026-11-29，已上线 2026-11-30）

平台超管在“保险公司 → 大屏幕账号”给保险公司建办公室挂墙屏幕用的账号（登录名 + 密码），屏幕在后台登录页用账号密码登录，落在保险大屏
`/screens/insurer`，看到的和这家保险公司的人扫码登录看到的完全一样，进不了别的任何页面（其他后台和农事接口 403 `INSURER_SCREEN_ONLY`，
本人提醒设置类接口 404，不收预警提醒）。“保险公司”列表的最近到期显示“还剩 N 天”，30 天内警示色；保险公司能在后台改名、停用、恢复，
**停用即让它的人（小程序和电脑）和它的大屏幕账号全部退出**。计划 `docs/plans/INSURER_ACCESS_PHASE5_PLAN_20261129.md`，
验收 `docs/plans/INSURER_ACCESS_PHASE5_ACCEPTANCE_20261129.md`。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `077_insurer_display_accounts.sql` | 新表 `iam.insurer_display_accounts`（属主 `huahai_admin_rpc_owner`，强制行级安全，只有属主策略）；平台管理函数 `admin_rpc.insurer_display_list / _create / _update / _set_password`（只授 `huahai_admin_login`）；农事侧 `farm.insurer_display_view()`（只授 `huahai_farm_runtime`）和两个内部函数；改写 075 的 `admin_rpc.insurer_screen_identity`（也认大屏幕账号，返回多 `kind`）与 `farm.insurer_can_read_unit`（多一支按 `farm.admin_id` 认大屏幕账号）、070 的 `admin_rpc.insurer_update`（停用作废全员会话、停用大屏幕账号；恢复时恢复大屏幕账号）与 `admin_rpc.insurer_json`（多 `next_expiry_in_days`）、076 的 `farm.insurer_alert_finish`（接受 `FAILED_FINAL`；服务号“已取消关注”回写绑定）；通用账号管理的 `admin_rpc.update_admin_user`、`create_user_role_change_request`、`create_user_access_change_request`、`apply_user_role_change_request`、`set_function_permissions` 改名包一层（原函数改名 `*_before_077`、原文属主不变），目标是保险公司管的电脑账号（075 人的账号、077 大屏幕账号）时拒绝（`INSURER_MANAGED_ACCOUNT`，后台 409“这是保险公司的账号，请到‘保险公司’页管理”），账号列表照常显示；075 正向脚本补“074 已执行”检查、076 正向脚本补“077 已执行就拒绝重跑”；074、075 的回退在大屏幕账号表还在时拒绝执行 | `rollback/077_insurer_display_accounts_down.sql`（还原 075、070、076 的原文和通用账号管理五个函数，删新函数和新表；**会停用全部保险大屏幕账号**，见下） |

可重复执行。**不改 `farm.can_read_unit`、不碰历史投影契约。** 建大屏幕账号只写 `iam.admin_users`（登录名、argon2id 密码摘要）、`iam.user_roles`（只 VIEWER）和本表，
**不写公司范围、基地范围、`function_permission_sets`、`farm.business_users`、`farm.insurer_members`**。

**上线前闸门（要用户授权）**：077 和 074–076 一起，在生产备份演练库（55859）上执行、回退、再执行，前后都核对 `farm._history_contract_ok()` 为 `t`、哈希不变。

**执行顺序：070 → … → 075 → 076 → 077 → 换代码（API、全部 farm worker、admin-web）。** 077 开头核 075、076 已执行（否则报“077 被拒绝：075 / 076 尚未执行”）。本期不改小程序。

**077 之后不要单独重跑 070–076 的正向脚本**：075、076 已有守卫，077 已执行时直接拒绝；070、072、074 没有守卫，077 之后被单独重跑会把它们改写过的函数写回旧版——070 写回旧的 `insurer_update` / `insurer_json`（停用保险公司不再踢人、不再停用大屏幕账号）、072 / 074 写回不认大屏幕账号和平台预览的 `insurer_can_read_unit`。失败方向都是“看不到”，不会多看；正式环境按顺序执行不会遇到。真要重跑，就按顺序一直重跑到 077。**以后的迁移若再改写 `insurer_update`、`insurer_json`、`insurer_can_read_unit`、`insurer_alert_finish`**（或通用账号管理那五个函数），必须同步更新 077 回退（它的依赖守卫只按函数名排除这些函数，挡不住，077 回退会静默写回旧版）。

```bash
# 以 huahai_owner（须满足 §10.7.4(d)）；在 16.8 的 076 之后执行
# 先核执行者：077 要 ALTER … RENAME / OWNER TO 通用账号管理五个函数（属主 huahai_admin_data_rpc_owner / huahai_admin_rpc_owner），
# 须是超级用户，或同时是这两个角色的成员；不满足时 077 会整体回滚（安全，但上线卡住）
psql -X -d huahai_iot -Atc "SELECT r.rolsuper OR (pg_has_role(current_user,'huahai_admin_data_rpc_owner','MEMBER') AND pg_has_role(current_user,'huahai_admin_rpc_owner','MEMBER')) FROM pg_roles r WHERE r.rolname = current_user"   # 必须是 t
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/077_insurer_display_accounts.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 必须仍是 t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_display_create(uuid,text,text,text,jsonb)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.insurer_display_view()','EXECUTE'), has_function_privilege('public','farm.insurer_display_view()','EXECUTE'), has_table_privilege('huahai_farm_runtime','iam.insurer_display_accounts','SELECT')"
# 期望 t | t | f | f
```

- **077 先于代码**：新代码的“大屏幕账号”标签和接口直接调 077 的函数，077 没执行时这一页报错、列表没有“还剩 N 天”；扫码登录的保险人员照常。
  反过来，077 已执行而代码还是旧的：大屏幕账号能被认出是保险电脑账号（只放行保险接口），但旧农事代码找不到它的业务人员，读不到任何东西——安全，不会多看。
- **nginx（后台，边缘与 IoT 两台都要加，少一层就 404）**：`deploy/nginx-admin-route-map.conf.example` 第 158–161 行，共 4 条，放进 `$huahai_admin_route_allowed`：
  `GET` / `POST …/insurers/{id}/display-accounts`、`PATCH …/insurers/{id}/display-accounts/{id}`、`POST …/insurers/{id}/display-accounts/{id}/password`。
  大屏幕账号登录走已有的 `POST /api/iot/admin/v1/auth/login`，读数据走 16.3–16.8 已放行的 `/api/iot/farm/v1/insurer/…`，农事 nginx 本期不新增。未登录探测应得 401/403，不能是 404。
- 不新增 env。会话时长由代码定（`AdminSettings.insurer_display_session_seconds`，默认 10 年），不用配置。

**“一直登录”说明（用户 2026-11-29 定）**：

- 只对保险公司的大屏幕账号：会话的空闲时长和最长时长都是 10 年，Cookie 也是 10 年。其他账号不变——普通后台账号、保险人员扫码登录的电脑账号空闲 15 分钟 / 最长 8 小时，养殖公司的大屏幕账号照旧。
- 只有这几种情况屏幕会退出：平台**重设密码**、**停用这个大屏幕账号**、**停用这家保险公司**、**回退 077**。改名不掉线。
- 续期不打断登录：屏幕开着时页面每 5 分钟调一次 `/auth/refresh`。大屏幕账号续期**不换令牌**，只把空闲到期时间顺延（最长到期时间本来就是 10 年）并换新的 CSRF、重写 Cookie；某次续期响应因断网、休眠没到浏览器，浏览器手里的令牌仍然有效，不会被判“令牌重用”而掉线。其他账号续期照旧换令牌、旧令牌重用即作废整个会话。
- Chrome 浏览器把 Cookie 有效期封顶在 400 天；屏幕开着时每 5 分钟续期一次、每次都重写 Cookie，会自动续上，所以实际不会到期。屏幕关机或页面关闭超过 400 天才需要重新输入密码。
- 屏幕电脑丢了、换了位置或怀疑密码泄露：在后台对这个账号点“重设密码”或“停用”，旧屏幕立即退出。

上线后核对：
- 平台超管给一家测试保险公司建一个大屏幕账号（密码只在建好时显示一次），用它在后台登录页登录 → 进 `/screens/insurer`，内容与这家保险公司的人扫码登录看到的一致；
  地址栏改 `/organizations`、`/insurers` 仍回保险大屏；直接请求后台其他接口 403 `INSURER_SCREEN_ONLY`。
- `SELECT idle_expires_at - issued_at, absolute_expires_at - issued_at FROM iam.admin_sessions WHERE user_id = <它的 admin_user_id> AND revoked_at IS NULL` 约 3650 天。
- `farm.business_users` 没有为它新增行（`SELECT count(*) FROM farm.business_users WHERE linked_admin_user_id = <它的 admin_user_id>` 为 0）。
- 停用这家测试保险公司 → 它的人的小程序和保险大屏、它的大屏幕账号都退出，大屏幕账号登录失败；恢复后大屏幕账号能直接登录（保险人员重新扫码登录）。

**回退：先回代码（API、全部 farm worker、admin-web 切回不含第 5 期代码的 release，去掉本节 4 条 nginx 放行并 reload），再回 077；之后才能按 16.8 回 076。**
只回代码、不回 077 也安全（见上）。

```bash
# 1) 回退之前：存下大屏幕账号登记（不含密码和手机号）
psql -X -d huahai_iot -Atc "COPY (SELECT display_account_id, insurer_id, admin_user_id, name, status, created_by, created_at FROM iam.insurer_display_accounts) TO STDOUT WITH CSV" \
  > /root/insurer_display_accounts_$(date +%Y%m%d%H%M).csv
# 2) 先切回不含第 5 期代码的 release；再：
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/077_insurer_display_accounts_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT to_regclass('iam.insurer_display_accounts'), to_regprocedure('farm.insurer_display_view()')"   # 两个都空
```

- **077 回退会停用全部保险大屏幕账号**：删表之前把登记过的每个电脑账号改成 `DISABLED`，并作废它们的全部电脑会话（否则回退后它们是只有 VIEWER 角色、
  没有公司范围的普通账号，默认带后台只读）。停用后脚本自检：还有登记账号不是 `DISABLED`（执行者绕不过 `iam.admin_users` 的行级安全，不满足 §10.7.4(d)）就报“077 回退被拒绝：有大屏幕账号没能停用”并整体回滚，不删表；075 回退同样自检。账号行、登录名、角色保留不删——所以这些登录名仍被占用，回退后再建同名账号会报“这个登录账号已经被占用”。
- 077 回退有依赖守卫：077 之外还有函数引用它的表或函数时拒绝执行。074、075 的回退在 `iam.insurer_display_accounts` 还在时拒绝执行（要先回 077）。
- 16.5 的整体回退顺序相应变为：077 → 076 → 075 → 074 → 073 → 072 → 071 → 070。

**回退 077 后再执行 077：恢复大屏幕账号**（以 huahai_owner，须满足 §10.7.4(d)；表在回退时已删，所以要用回退前第 1 步存下的名单）：

```bash
# 再执行 077（本节开头的步骤）后：先登记、再改回 ACTIVE（顺序不能反，否则账号会短暂成为普通“无公司范围账号”）；
# 只恢复“登记时在用、保险公司仍在用、电脑账号仍只有 VIEWER 角色”的，其余保持停用
psql -X -v ON_ERROR_STOP=1 -d huahai_iot <<'SQL'
BEGIN;
CREATE TEMP TABLE saved(display_account_id uuid, insurer_id uuid, admin_user_id uuid, name text, status text,
                        created_by uuid, created_at timestamptz) ON COMMIT DROP;
\copy saved FROM '/root/insurer_display_accounts_<时间>.csv' WITH CSV
INSERT INTO iam.insurer_display_accounts(display_account_id, insurer_id, admin_user_id, name, status, created_by, created_at)
SELECT s.display_account_id, s.insurer_id, s.admin_user_id, s.name, s.status, s.created_by, s.created_at FROM saved s
JOIN farm.insurers i ON i.insurer_id = s.insurer_id
WHERE NOT EXISTS (SELECT 1 FROM iam.user_roles r JOIN iam.roles ro ON ro.role_id = r.role_id
                  WHERE r.user_id = s.admin_user_id AND ro.role_code <> 'VIEWER')
ON CONFLICT DO NOTHING;
UPDATE iam.admin_users u SET status = 'ACTIVE'
FROM iam.insurer_display_accounts d JOIN farm.insurers i ON i.insurer_id = d.insurer_id
JOIN saved s ON s.display_account_id = d.display_account_id
WHERE u.user_id = d.admin_user_id AND d.status = 'ACTIVE' AND i.status = 'ACTIVE' AND u.status = 'DISABLED';
COMMIT;
SQL
```

- 恢复后旧会话仍是作废的：每块屏幕要在现场重新输入一次登录名和密码（密码没变）；忘了密码就在后台“重设密码”。
- 以上已在本地测试库验证（一个事务里回退 077 → 再执行 077 → 按名单恢复，然后整体回滚）：回退后账号 `DISABLED`、再执行后身份为空；恢复后 42 个在用大屏幕账号全部回到 `ACTIVE`，身份 `kind=DISPLAY`、`insurer` 不为空。
- 回退前没存名单：大屏幕账号属于哪家保险公司已无从得知，只能在后台给每家保险公司**新建**大屏幕账号（用新的登录名，旧登录名仍被占用）；旧账号保持停用。
- 恢复后核对：`SELECT admin_rpc.insurer_screen_identity(<admin_user_id>)` 的 `kind` 为 `DISPLAY`、`insurer` 不为空（以 `huahai_admin_login` 调用）；屏幕登录后进保险大屏。

### 16.10 AI 分析报告（094–096）：承保基地 AI 分析报告第 1 期（2026-12-05，2026-12-07 已上线）

平台管理员在保险授权里填“保险期”；任务 `ai-reports` 按保险期给每个基地自动出月报 / 季报 / 年报（保险公司版、养殖公司版两份 PDF）；
保险公司在保险大屏 / 小程序里看和下载（数据种类“报告和检测资料”管）；平台按公司开通后，养殖公司能看公司版。
设计 `docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`，计划 `docs/plans/INSURER_AI_REPORT_PHASE1_PLAN_20261205.md`。

**2026-12-07 已按本节在生产执行**（16.10–16.12 一次上线，记录见 `docs/operations/deploy-history.md`）。以后照本节操作时，凡是碰服务器的步骤（备份、执行迁移、换代码、装服务、改 nginx、改开关、上传小程序）
都是 L2 动作：每一步执行前都要用户明确同意。命令里的库名、路径照前面各节的写法，真实地址、密码不写进本文件。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `094_ai_report_core.sql` | 授权加保险期两栏 `insured_from` / `insured_until`（新建授权时默认填成授权有效期，已有授权留空等平台补填）；报告三张表 `farm.ai_reports` / `ai_report_jobs` / `ai_report_versions`（版本只增不改）；按公司开通开关 `farm.company_ai_report_access` 和修改记录；`farm.media_assets.upload_purpose` 加 `AI_REPORT_INSURER`、`AI_REPORT_COMPANY`；后台函数 `admin_rpc.insurer_grant_set_insured`、`company_ai_report_access_list / _set` | `rollback/094_ai_report_core_down.sql`（**删表删栏：报告记录、公司开通状态、各授权填好的保险期全部丢掉**；审计日志保留） |
| `095_ai_report_worker.sql` | 任务用的函数 `farm.ai_report_grants / _enqueue / _claim / _renew / _context / _save_llm / _finish / _empty / _fail` 和两个读数函数；改写 `farm.runtime_task_scopes`（认 `ai-reports`） | `rollback/095_ai_report_worker_down.sql` |
| `096_ai_report_access.sql` | 读取函数：保险人员 `farm.insurer_ai_reports()` / `insurer_ai_report_asset(uuid)`、平台预览 `farm.insurer_ai_reports_preview(uuid)` / `insurer_ai_report_asset_preview(uuid,uuid)`、养殖公司 `farm.company_ai_reports()` / `company_ai_report_asset_station(uuid)`（含“同一基地只露一串”的规则）；后台 `admin_rpc.insurer_ai_report_list(uuid)` / `insurer_ai_report_regenerate(uuid,jsonb)` | `rollback/096_ai_report_access_down.sql` |

三条都可重复执行，都不在历史投影契约内（执行前后 `farm._history_contract_ok()` 应一直是 `t`）。094 要求 077 和 090 已执行；095、096 都要求 094 已执行，彼此不依赖。

**执行顺序：090–093 已在生产 → 094–099。** 本节与 16.11 的迁移原编号 078–083，2026-12-07 改编号为 094–099，排在已上线的病虫害拍照识别 090–093（第 18 节）之后；任何环境都按 090–093 → 094 → … → 099 的顺序执行。
094 与 090 改同一个上传用途检查 `farm.media_assets_upload_purpose_check`：094 写的是两者的并集（090 的六个值 `POND_MAP`、`ALERT_RULE_IMPORT`、`LAB_REPORT`、`QUALITY_REPORT`、`REPORT_STANDARD_SOURCE`、`KB_RECOGNITION`，加 `AI_REPORT_INSURER`、`AI_REPORT_COMPANY`）；090 没执行时 094 拒绝执行（报“先执行 090–093”）。
**094 之后不要单独重跑 090 的正向脚本**：090 会把这个检查重写成它自己的六个值，`AI_REPORT_INSURER` / `AI_REPORT_COMPANY` 随之消失（已有 AI 报告文件时在 `ADD CONSTRAINT` 失败；没有时静默去掉，之后报告任务写文件会被拒）。真要重跑 090，之后紧接着重跑 094。
平台预览和公司“同一基地只露一串”都在 096 里，没有额外要部署的东西。

#### 16.10.1 上线顺序

**（090–093 已在生产）备份数据库 → 094 → 095 → 096 → 后端（API 进程）→ 新服务单元 `huahai-farm-ai-reports` → 网页（admin-web）→ 小程序。** 每一步都先问用户。

- **后端必须在 096 之后换。** API 进程同时提供后台接口和农事接口：后台的保险期、开通开关接口要 094，报告列表 / 重新生成要 096；
  农事侧保险公司和养殖公司的报告接口要 096。096 没执行就换代码，这些新接口报 500（其它接口不受影响）。
- **任务服务要在 095、096 都执行之后才启动**（095 没执行时 `runtime_task_scopes` 不认 `ai-reports`，任务起不来）。
- 旧代码不碰这三条迁移的对象，所以 094–096 可以提前执行。

```bash
# 0) 备份（照 §11 的做法，存到服务器上的备份目录）；确认备份文件大小正常再往下
# 1) 以 huahai_owner 执行（须满足 §10.7.4(d)）；三条接着执行，每条前后核对历史契约
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
for f in 094_ai_report_core 095_ai_report_worker 096_ai_report_access; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 必须仍是 t | 39d7a31c…f8b1
# 2) 权限核对
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_grant_set_insured(uuid,date,date,jsonb)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.ai_report_claim()','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.insurer_ai_reports()','EXECUTE'), has_function_privilege('huahai_admin_login','admin_rpc.insurer_ai_report_list(uuid)','EXECUTE'), has_function_privilege('public','farm.insurer_ai_reports()','EXECUTE'), has_table_privilege('huahai_farm_runtime','farm.ai_reports','SELECT')"
# 期望 t | t | t | t | f | f
```

**上线前只读检查（不改任何东西；以超级用户执行，两条都过了才往下走）**：

```bash
# 3) 平台指标目录：报告用到的 8 个指标都要在 iot.runtime_metric_catalog() 里，且单位与代码里的 METRIC_REGISTRY 一字不差
#    （气象 41101 ℃、41102 %、41104 m/s、41115 °、41117 mm；水质 41201 ℃、41202 —（全角破折号）、41206 mg/L）
psql -X -d huahai_iot -Atc "SELECT x.code, e->>'unit' AS catalog_unit, x.unit AS expected_unit, (e->>'unit') IS NOT DISTINCT FROM x.unit AS ok
  FROM (VALUES (41101,'℃'),(41102,'%'),(41104,'m/s'),(41115,'°'),(41117,'mm'),(41201,'℃'),(41202,'—'),(41206,'mg/L')) x(code,unit)
  LEFT JOIN jsonb_array_elements(iot.runtime_metric_catalog()) e ON (e->>'code')::int = x.code ORDER BY x.code"
# 期望 8 行，最后一栏全是 t
# 4) 要出报告的养殖公司都已开通农事（farm.site_settings.farm_enabled_at 有值）
psql -X -d huahai_iot -Atc "SELECT o.organization_id, o.name, s.farm_enabled_at FROM iot.organizations o
  LEFT JOIN farm.site_settings s ON s.organization_id = o.organization_id
  WHERE o.organization_id IN (<目标公司编号，逗号分隔，每个加引号>) ORDER BY o.name"
# 期望每家公司第三栏都有时间
```

- 第 3) 条不过的后果：目录里缺这几个指标，读数根本收不进来；单位不一致（例如写成 `°C`），报告取数时按单位核对会把这些读数整批丢掉。
  气象读数全丢时报告里没有第三节；**授权只开了“天气”、没开“读数和曲线”的，整期一条合格读数都没有，报告是 EMPTY（不出文件）**。
  水质单位不一致同理（水质读数也按单位核对）。不过就先停下来查目录，别填保险期。
- 第 4) 条不过的后果：`ai-reports` 任务按 `farm.runtime_task_scopes` 选公司，没开通农事（也没有质量报告 / 化验任务记录）的公司
  **永远不会被选到**，填了保险期也不出报告。

**换后端**：与前面各节一样，从干净检出的已提交 SHA 构建 release，给 `huahai-iot-admin.service` 加 drop-in 指向新 release，
`systemctl daemon-reload` 后重启；用 `systemctl status` 和 `/proc/<主进程>/cwd` 确认跑在新 release 上。
依赖不变：报告用到的 `reportlab`、`pillow` 已在 `deploy/farm/requirements-report-runtime.candidate.lock` 里。

**装新服务单元**（示例 `deploy/farm/huahai-farm-ai-reports.service.example`、`deploy/farm/farm-ai-reports.env.example`）：

```bash
install -o root -g root -m 0644 deploy/farm/huahai-farm-ai-reports.service.example /etc/systemd/system/huahai-farm-ai-reports.service
install -o root -g huahai-iot-admin -m 0640 deploy/farm/farm-ai-reports.env.example /etc/huahai-iot-admin/farm-ai-reports.env
# 编辑 /etc/huahai-iot-admin/farm-ai-reports.env：HUAI_FARM_TASK_INTERVAL_SECONDS=60（必须填，示例里留空）；两个开关先保持 false
# ExecStart / WorkingDirectory 要指向与 API 同一个 release（照其它 farm worker 的 drop-in 写法）
systemctl daemon-reload && systemctl enable --now huahai-farm-ai-reports.service
systemctl status huahai-farm-ai-reports.service; journalctl -u huahai-farm-ai-reports.service -n 50
```

- 任务名 `ai-reports`，`--all-companies` 轮转所有公司；每家公司的“排期”在进程内节流（启动后第一轮立即排，之后距上次满 10 分钟或北京时间换了钟点才再排），
  每轮另外领一条生成任务做完。只装这一个单元，不建 `@` 实例。
- **模型开关**：`HUAI_FARM_AI_REPORT_LLM_ENABLED`、`HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED` 两个都是 `true`，
  且 `farm-common.env` 里 `HUAI_SENSOR_VISION_API=bailian`、`HUAI_SENSOR_VISION_ENDPOINT` / `_ALLOWED_ORIGIN` / `_MODEL` / `_KEY_FILE` 都齐全，才会调模型写“AI 小结”；
  否则报告照常生成，小结记“未开启”。外发给模型的只有程序算好的汇总统计数字。
  **用户 2026-12-05 已同意外发统计数字；上线时按 L2 规矩再向用户确认一次，才把两个开关改成 `true`**，改完 `systemctl restart huahai-farm-ai-reports`。
  示例里两个开关都是 `false`。（实际代码读的变量名就是这三个：`HUAI_FARM_TASK_INTERVAL_SECONDS`、`HUAI_FARM_AI_REPORT_LLM_ENABLED`、`HUAI_FARM_REPORT_EXTERNAL_PROCESSING_APPROVED`，
  与计划一致；只是间隔在示例里按部署检查的要求留空、上线时填 60。）
- **上线那一刻，保险期里已经结束的各月（以及已结束的季、年）会自动补出**：任务第一轮排期就把保险期内、北京今天之前已结束的各期都排进队列，
  然后一轮一条地生成。授权多、保险期长时会持续一段时间，属正常。

**网页**：admin-web 换静态资源（保险公司页的“保险期”和“AI 分析报告”标签、公司管理的开通开关、保险大屏和公司侧的报告列表）。

**小程序**：在小程序仓库的分支 `claude/mini-ai-reports-20261205` 上；上传开发版 / 提交审核是单独的 L2 步骤，要用户另外同意。必须在后端换好之后。

#### 16.10.2 nginx 放行（两层都要加，少一层就 404）

示例都已写好，同步到现网 map 后**各自** `nginx -t` 再 reload；未登录探测这些路径应得 401/403，不能是 404。

1. **农事**（`deploy/farm/nginx-farm-route-map.conf.example` 的第一个 map `$huahai_farm_route_allowed`，**边缘和中继两层各加一次**），共 4 条：
   `GET /api/iot/farm/v1/insurer/ai-reports`、`POST …/insurer/ai-reports/{uuid}/access`、`GET …/insurer/ai-reports/{uuid}/download`、
   `GET …/organizations/{uuid}/ai-reports`（养殖公司的文件走已有的 media access-url / download，不新增）。
2. **后台**（`deploy/nginx-admin-route-map.conf.example` 的 `$huahai_admin_route_allowed`，**边缘与 IoT 两台都要加**），共 5 条：
   `GET /api/iot/admin/v1/organizations/ai-report-access`、`PUT …/organizations/{id}/ai-report-access`、
   `GET …/insurers/{id}/ai-reports`、`POST …/insurers/{id}/ai-reports/{id}/regenerate`、`PUT …/insurers/{id}/grants/{id}/insured-period`。

#### 16.10.3 上线后要做的事

**顺序不能反：先开通公司，再填保险期。** 填保险期后任务第一轮就把已结束的各期补出来；那时公司还没开通，这些期就只出保险公司版、
不出公司版，之后开通也不会自动补，要在后台逐份“重新生成”才有公司版。

1. **需要的公司先开通**（公司管理 → AI 分析报告开关，要写原因）。不开通，养殖公司看不到公司版；保险公司那边不受影响。
2. **再由平台管理员给授权填保险期**（保险公司页 → 授权 → 保险期）。已有授权的保险期是空的，不填就不出报告。
   授权的数据种类**必须含“报告和检测资料”，并且至少再开“读数和曲线”“天气”中的一种**：没开“报告和检测资料”的授权不出报告；
   两种读数都没开的，每期都没有合格读数，报告全是 EMPTY（不出文件）。
3. **用线上已有的雨量读数把算法回算一遍，人工核对算得对**（设计稿 §15 第 5 条）。核对不过就先关掉相关公司 / 不填保险期，别让报告发出去。
4. 核对：在后台“AI 分析报告”标签看到报告从排队到“已生成”；保险人员能看和下载保险公司版；开通的公司能看公司版、看不到任何保险公司信息；
   测试公司 / 测试基地不出报告。
5. 保险期改了，旧保险期的报告对保险公司和养殖公司都会消失，新保险期重新出——这是设计如此。

#### 16.10.4 回退：停新服务 → 096 回退 → 095 回退 → 094 回退

**094 在库里时要回退 090（第 18 节），必须先回退 099–094**（099 → 098 → 097 按 16.11.4，再 096 → 095 → 094 按本节）。090 的回退脚本把上传用途检查改回 090 之前的五个值，会把 `AI_REPORT_INSURER`、`AI_REPORT_COMPANY` 一起删掉；库里已有 AI 报告文件时，它在 `ADD CONSTRAINT` 这一步失败、整体回滚。094 的回退只恢复 090 的六个值，不影响病虫害识别照片。

先停新服务（下面第一行），再回代码（API、admin-web 切回上一 release，去掉本节 9 条 nginx 放行并 reload），然后才回库。只回代码、不回库也安全：旧代码不碰这三条迁移的对象。

```bash
systemctl disable --now huahai-farm-ai-reports.service
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/096_ai_report_access_down.sql
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/095_ai_report_worker_down.sql
# 094 回退前，必须先处理 AI 报告用途的文件（见下），否则 094 回退会拒绝执行
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/094_ai_report_core_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), to_regclass('farm.ai_reports')"   # t | 空
```

**094 回退前处理 AI 报告文件**：094 回退要把 `farm.media_assets.upload_purpose` 的检查改回 090 的六个值（`KB_RECOGNITION` 保留），库里只要还有
`AI_REPORT_INSURER` / `AI_REPORT_COMPANY` 的行就拒绝执行。这些行有两种：一种是报告版本指向的 PDF（私有文件目录下以文件编号命名的文件）；
另一种是“内容没变、沿用旧版”时任务留下的行，`upload_state='FAILED'`、没有任何版本指向、磁盘上也没有文件。
`upload_purpose` 改不了（有触发器拦着），只能删行。以超级用户或带 BYPASSRLS 的属主（表开着强制行级安全），在 096、095 回退之后、094 回退之前：

```bash
# a) 先存整行（全部列，恢复时要用），文件另行备份
psql -X -d huahai_iot -Atc "COPY (SELECT * FROM farm.media_assets WHERE upload_purpose IN ('AI_REPORT_INSURER','AI_REPORT_COMPANY')) TO STDOUT WITH CSV" \
  > /root/ai_report_assets_$(date +%Y%m%d%H%M).csv
# b) 按清单里 upload_state 为 VERIFIED 的编号，把私有文件目录下同名文件挪到备份目录（不要直接删）
# c) 删行（单条语句本身就是一个事务；若被别的表的外键拒绝，说明有别的地方引用，停下来查，不要硬删）
psql -X -v ON_ERROR_STOP=1 -d huahai_iot -c "DELETE FROM farm.media_assets WHERE upload_purpose IN ('AI_REPORT_INSURER','AI_REPORT_COMPANY')"
```

- **c) 和 094 回退要紧接着执行。** c) 一旦执行，报告版本就指向不存在的文件行；这时如果改主意不回退 094、要往前继续用，
  必须先用 a) 的清单和 b) 挪走的文件把这些行和文件恢复回去，否则已有报告都打不开。

以上三步没有在库上演练过，第一次用前先在备份恢复出的演练库上走一遍。回退 094 后再执行 094：已有授权的保险期为空、所有公司回到没开通，要重新填 / 重新开；
旧报告不会回来，任务会按保险期重新补出。

#### 16.10.5 删测试保险公司前先清 AI 报告（`sql/ops/delete_insurer_test_data.sql` 的已知限制）

`delete_insurer_test_data.sql` 写于 094 之前，不认识 AI 报告：这家保险公司一旦出过报告，`farm.ai_reports` 对授权和保险公司的外键会让脚本
在删授权那一步失败、整体回滚（安全，但删不掉）；报告版本表只增不改，也不能直接 DELETE。在跑那个脚本之前，先单独清这家的 AI 报告：

1. **先在后台把这家保险公司停用**（保险公司页 → 停用）。保险公司停用后，任务的排期（095 `farm.ai_report_grants` / `ai_report_enqueue`
   要求保险公司 ACTIVE）不会再给它建报告；已排队的任务被领到时取数会报“不存在”并记失败、不再重试，所以清掉之后不会再冒出新报告。
2. 再以超级用户或带 BYPASSRLS 的 `huahai_owner` 跑下面这段（单个事务；先把 `COMMIT` 换成 `ROLLBACK` 试跑一遍看行数）。
   开头的检查照 `delete_insurer_test_data.sql`：编号、名称（与库里完全一致）都对，且已停用，才往下走，否则报错、什么都不改。

```bash
psql -X -v ON_ERROR_STOP=1 -d huahai_iot -v insurer_id=<保险公司编号> -v insurer_name='<保险公司名称>' <<'SQL'
BEGIN;
SET LOCAL lock_timeout = '5s';
SELECT pg_catalog.set_config('ops.delete_insurer_id', :'insurer_id', true) AS insurer_id,
       pg_catalog.set_config('ops.delete_insurer_name', :'insurer_name', true) AS insurer_name;
DO $guard$
DECLARE
  v_insurer uuid := pg_catalog.current_setting('ops.delete_insurer_id')::uuid;
  v_name text := pg_catalog.current_setting('ops.delete_insurer_name');
  ins farm.insurers%ROWTYPE;
BEGIN
  SELECT * INTO ins FROM farm.insurers WHERE insurer_id = v_insurer FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION '保险公司 % 不存在', v_insurer; END IF;
  IF ins.status <> 'SUSPENDED' THEN
    RAISE EXCEPTION '保险公司「%」现在是 %，只能清已停用（SUSPENDED）的保险公司：先在平台后台停用', ins.name, ins.status;
  END IF;
  IF ins.name IS DISTINCT FROM v_name THEN
    RAISE EXCEPTION '名称不符：编号 % 在库里叫「%」，参数 insurer_name 是「%」，未做任何改动', v_insurer, ins.name, v_name;
  END IF;
END $guard$;
CREATE TEMP TABLE air_r ON COMMIT DROP AS SELECT report_id FROM farm.ai_reports WHERE insurer_id = :'insurer_id';
CREATE TEMP TABLE air_a ON COMMIT DROP AS
  SELECT insurer_asset_id AS asset_id FROM farm.ai_report_versions WHERE report_id IN (SELECT report_id FROM air_r)
  UNION SELECT company_asset_id FROM farm.ai_report_versions WHERE report_id IN (SELECT report_id FROM air_r) AND company_asset_id IS NOT NULL;
SELECT (SELECT count(*) FROM air_r) AS reports, (SELECT count(*) FROM air_a) AS files;
-- 版本表平时只增不改：只在本事务里临时关掉保护触发器，删完立刻打开
ALTER TABLE farm.ai_report_versions DISABLE TRIGGER immutable_history;
DELETE FROM farm.ai_report_versions WHERE report_id IN (SELECT report_id FROM air_r);
ALTER TABLE farm.ai_report_versions ENABLE TRIGGER immutable_history;
DELETE FROM farm.ai_report_jobs WHERE report_id IN (SELECT report_id FROM air_r);
DELETE FROM farm.ai_reports WHERE report_id IN (SELECT report_id FROM air_r);
DELETE FROM farm.media_assets WHERE upload_purpose IN ('AI_REPORT_INSURER','AI_REPORT_COMPANY')
  AND asset_id IN (SELECT asset_id FROM air_a);
COMMIT;
SQL
```

- 删之前记下 `air_a` 里的文件编号，事务提交后把私有文件目录下这些同名文件挪走（不在库里就不会被下载到）。
- 任务“内容没变、沿用旧版”时留下的 `upload_state='FAILED'` 文件行没有任何版本指向、只记了养殖公司，没法可靠地认出是哪家保险公司的，
  这里不删；它们磁盘上没有文件、谁也下载不到，无害，回退 094 时由 16.10.4 的第 c) 步一并清掉。
- **删掉一家保险公司可能改变养殖公司看到的是哪一串报告**：同一基地有几家保险公司各出一串时，公司只看排在最前的那一串（096 的规则）；
  这家的报告删掉后，原来被它占住的窗口会改由下一家保险公司的报告顶上（公司版内容可能不同）。
- 之后再照脚本头部的用法跑 `delete_insurer_test_data.sql`（先 `dry_run=1`）。
- 这一段也没有在库上演练过；以后如果把它并进 `delete_insurer_test_data.sql`，要补本地库测试。

#### 16.10.6 本地测试（发布前）

094–096 的迁移测试和接口测试对本地测试库的状态要求相反，**不能在同一个库状态下一起跑**：

- `tests/farm/test_ai_report_094_postgres.py`、`test_ai_report_095_postgres.py`、`test_ai_report_096_postgres.py`：要求本地专用测试库**停在 093**
  （077 底子上已提交 090–093，094–096 都没执行）、审计表是空的；每个用例在事务里执行迁移、结束整体回滚。
- 接口测试（如 `tests/farm/test_insurer_ai_reports_postgres.py`、`tests/farm/test_ai_report_company_postgres.py`、`tests/admin/test_ai_report_admin_api.py`）：要求 094–096 **已提交**在库里。
- 做法：两个都是全新建的本地库分开跑——先在停在 093 的库跑三条迁移测试；再用另一个停在 093 的全新库执行 094–096 后跑接口测试
  （测试只认本地专用库名，所以“另一个库”的做法是从 093 状态的模板库 `createdb -T` 重建）。都在本机 `127.0.0.1`，不连线上。
- 不依赖数据库的部分：`uv run --extra dev pytest tests/farm/test_insurer_catalog.py tests/farm/test_alert_nginx_routes.py tests/farm/test_report_runtime_candidate_lock.py -q`。

### 16.11 地块底座（097–099）：承保基地 AI 分析报告第 2 期（2026-12-05，2026-12-07 已上线）

种植基地的地块（代码里是 `FIELD`）有了档案（作物、土壤质地、田间持水量）、能登记盒子和土壤探头、能看土壤四项读数；
基地气象站的七项实测（含“近 24 小时雨量”）在公司侧和保险侧都能看；平台后台加“作物管理”页（全平台一份作物清单）；
保险公司授权里可以勾地块，读数、设备、天气这几类对地块生效；AI 分析报告加上地块。
设计 `docs/plans/INSURER_CROP_AI_REPORT_DESIGN_20261204.md`，计划 `docs/plans/INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md`
（作物清单按 `docs/plans/INSURER_FIELD_CROPS_ADDENDUM_20261205.md`），验收 `docs/plans/INSURER_FIELD_BASE_PHASE2_ACCEPTANCE_20261205.md`。

**2026-12-07 已按本节在生产执行**（16.10–16.12 一次上线，记录见 `docs/operations/deploy-history.md`）。以后照本节操作时，备份、执行迁移、换代码、改 nginx、上传小程序都是 L2 动作，每一步执行前都要用户明确同意。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `097_field_device_context.sql` | 平台作物清单 `farm.crops`（内置荔枝 / 龙眼 / 圣女果 / 沉香）和平台函数 `admin_rpc.crop_list / crop_create / crop_update / crop_delete`（只授 `huahai_admin_login`，只平台超管能用）；地块档案 `farm.field_profiles` 和修改记录 `farm.field_profile_events`（强制行级安全）；设备登记四个函数（`farm.pond_admin_unit`、`admin_rpc.pond_options`、`farm.pond_point_options`、`farm.pond_gateway_relations`）从只认塘口放开到塘口和地块 | `rollback/097_field_device_context_down.sql`（删表；**还有地块档案、修改记录、后台新加的作物或被停用的内置作物时拒绝执行**，要回退得先导出备份并清掉，见 16.11.4；审计日志保留） |
| `098_station_weather_rows.sql` | `farm.station_weather_rows(uuid,bigint,bigint,integer[])`：按基地读气象站读数（不绑定报告任务），公司侧和保险侧的“气象实测”用它 | `rollback/098_station_weather_rows_down.sql`（只删函数） |
| `099_ai_report_fields.sql` | 重写 095 的两个函数：`farm.ai_report_scope_units`（可出报告的范围从“塘”变成“塘或地块”）、`farm.ai_report_context`（每个单元多带类型、作物、土壤质地、田间持水量） | `rollback/099_ai_report_fields_down.sql`（两个函数还原为 095 原文；已出的含地块的报告留着，仍能看） |

三条都可重复执行，都不在历史投影契约内（执行前后 `farm._history_contract_ok()` 不变）。097、098 只要求 077 已执行，**不依赖第 1 期（094–096）**；
099 要求 095 和 097 都已执行。

#### 16.11.1 上线顺序

**执行顺序：090–093 已在生产 → 094–099。** 16.10 与本节的迁移原编号 078–083，2026-12-07 改编号为 094–099，排在已上线的病虫害拍照识别 090–093（第 18 节）之后；任何环境都按 090–093 → 094 → … → 099 的顺序执行。

**（090–093 已在生产）备份数据库 → 097 → 098 →（第 1 期的 094–096 已经上了才执行）099 → 后端（API 进程和 `huahai-farm-ai-reports`）→ 网页（admin-web）→ 小程序。** 每一步都先问用户。

- 097、098 可以先于第 1 期上线；099 必须等 094–096 都上了以后（095 的两个函数是它要改的对象）。
- **097 先上时，新代码上线前不要新建地块**：097 让旧后端的设备登记下拉（`/ponds`）也列出地块，旧网页会把地块当成塘口显示和登记。
- **后端和网页必须一起换，不能只换一边。** 新网页的报告中心、检测资料、设备登记、地块页都要后端返回的 `unit_type`（塘口 / 地块）；
  旧后端不返回时，网页把单元按旧规则处理（地块会被当成塘口或读不出来）。后端先换、网页紧接着换，中间不要隔天。
- 后端换代码要在 097、098 之后：新后端的地块档案、作物下拉、作物管理、气象实测接口要这两条迁移，没执行时这些接口报 500（其它接口不受影响）。
- 第 1 期已上线时，`huahai-farm-ai-reports` 要和 API 用同一个 release 一起换（报告引擎从 v1 升到 v3（提示词 5 → 7）、模板从 v3 升到 v4），099 要先于它执行。
  **099 和这个服务紧挨着做**：执行 099 前先 `systemctl stop huahai-farm-ai-reports`，099 执行完、换好新 release 后马上 `systemctl start huahai-farm-ai-reports`，
  中间不做别的；否则旧引擎（v1）在 099 之后会把地块当成没有水质数据的塘口写进报告（理由同 16.11.4）。
- 本机测试环境要用 `uv run --extra dev --extra documents …`（报告测试要 `pypdf`）。

```bash
# 0) 备份（照 §11）；确认备份文件大小正常再往下
# 1) 以 huahai_owner 执行（须满足 §10.7.4(d)）
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # t | 39d7a31c…f8b1
for f in 097_field_device_context 098_station_weather_rows; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
# 第 1 期（094–096）已执行时才执行 099：先停报告服务，099 之后换好新 release 立刻再启动（见上）
systemctl stop huahai-farm-ai-reports
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/099_ai_report_fields.sql
# …换好新 release（16.11.1 的“后端”一步）后：systemctl start huahai-farm-ai-reports
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 必须仍是 t | 39d7a31c…f8b1
# 2) 权限核对
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.crop_list()','EXECUTE'), has_function_privilege('huahai_admin_login','admin_rpc.crop_delete(text,bigint,jsonb)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.station_weather_rows(uuid,bigint,bigint,integer[])','EXECUTE'), has_table_privilege('huahai_farm_runtime','farm.field_profiles','UPDATE'), has_table_privilege('huahai_farm_runtime','farm.crops','INSERT'), has_function_privilege('public','admin_rpc.crop_list()','EXECUTE')"
# 期望 t | t | t | t | f | f
psql -X -d huahai_iot -Atc "SELECT crop_code, name, builtin, status FROM farm.crops ORDER BY sort_order"
# 期望 4 行：lychee 荔枝 / longan 龙眼 / cherry_tomato 圣女果 / agarwood 沉香，都是 t | ACTIVE
```

- 097 第一次执行会打印几条 `NOTICE: trigger … does not exist, skipping` / `policy … does not exist, skipping`，098 打印旧签名 `does not exist, skipping`，都正常。
- 097 开头有两道前置检查：077 没执行、或库里是改版前的旧 097（地块档案带 `crop_name` 列，只在本机库出现过）都直接拒绝。

**上线前只读检查（不改任何东西）**：气象七项要在平台指标目录里、单位与代码一字不差，否则“气象实测”这一项一直是“无数据”。
在第 1 期 16.10.1 第 3) 条的基础上，多核对大气压力 41103（hPa）和光照强度 41105（lux）：

```bash
psql -X -d huahai_iot -Atc "SELECT x.code, e->>'unit' AS catalog_unit, x.unit AS expected_unit, (e->>'unit') IS NOT DISTINCT FROM x.unit AS ok
  FROM (VALUES (41101,'℃'),(41102,'%'),(41103,'hPa'),(41104,'m/s'),(41105,'lux'),(41115,'°'),(41117,'mm')) x(code,unit)
  LEFT JOIN jsonb_array_elements(iot.runtime_metric_catalog()) e ON (e->>'code')::int = x.code ORDER BY x.code"
# 期望 7 行，最后一栏全是 t；缺哪项，那一项在页面上就一直写“无数据”（其余几项不受影响）
```

**小程序**：在小程序仓库的集成分支 `claude/mini-field-base-20261205` 上（第 2、3 期的小程序改动都在这一支）；上传开发版 / 提交审核是单独的 L2 步骤。必须在后端换好之后。

#### 16.11.2 nginx 放行（两层都要加，少一层就 404）

示例都已写好，同步到现网 map 后**各自** `nginx -t` 再 reload；未登录探测这些路径应得 401/403，不能是 404。

1. **农事**（`deploy/farm/nginx-farm-route-map.conf.example` 的第一个 map `$huahai_farm_route_allowed`，**边缘和中继两层各加一次**），共 4 条：
   `GET /api/iot/farm/v1/organizations/{uuid}/units/{uuid}/field-profile`、`PUT …/units/{uuid}/field-profile`、
   `GET …/organizations/{uuid}/stations/{uuid}/weather-observed`、`GET …/organizations/{uuid}/crops`（养殖公司建地块时的作物下拉）。
2. **后台**（`deploy/nginx-admin-route-map.conf.example` 的 `$huahai_admin_route_allowed`，**边缘与 IoT 两台都要加**），作物管理 4 条：
   `GET /api/iot/admin/v1/crops`、`POST …/crops`、`PATCH …/crops/{code}`、`POST …/crops/{code}/delete`（删除用 POST，部署检查不允许 DELETE 路由）。
   这 4 条由后台 API 提供（`src/huahai_iot_admin/crop_admin.py`，和保险公司页同一个进程，只平台超管能用）。
3. **保险侧没有新路由**：地块走已有的 `/api/iot/farm/v1/insurer/units/{uuid}`、`…/readings`、`…/readings/series`、`…/devices`、`…/weather`
   （气象实测放在 `…/weather` 的 `observed` 里）、`/insurer/home`。

#### 16.11.3 上线后平台管理员要做的事

1. **建地块、填作物**：后台“基地” → 打开这个基地 → 新建地块（基地只有塘时在右上角“…”里），选作物；要判干旱的再填土壤质地和田间持水量（按体积含水率）。
   作物清单不够用时，先在“人员与公司 → 作物管理”里新增（新加的作物没有低温判断）。
2. **装好设备后登记**：盒子和土壤探头照常走安装向导 / 设备登记，选这块地块（只有地块、没有塘的基地也能选）。
   只显示真实设备上报的合格读数。探头里的氮磷钾（41307–41309）是“暂存值”，不是实测：首页、保险侧、AI 分析报告和预警都不用；
   探头型号采集了这三项时，本公司大屏和后台凡是带数值的地方都显示为“氮 / 磷 / 钾（参考值）”；型号和采集配置里选指标时仍用平台指标名“速效氮 / 磷 / 钾”。
   探头给 0（电导率太低、没有输出）时，大屏地块画面显示“无数据”，“基地感知能力”不列这一项；塘口大屏和后台照实显示原始读数。
   大屏设过指标或通道白名单的，要把这三项加进去才显示数值。
   “基地感知能力”十类全部按真实数据点亮：氨氮、亚硝酸盐没有数据时不亮；选中地块时用这块地的探头读数和基地气象站。
   五插针探头的寄存器：功能码 03，0004H–0006H 依次为氮、磷、钾，u16，倍率 1，mg/kg（厂家说明书第 13 页）。
3. **到“基地气象站”里勾测点**：气象站的盒子登记到这个基地任意一个塘或地块后，在“基地” → 打开这个基地 → 右上角“…” → 气象站，勾上它，保存。
   不勾，页面写“这个基地还没有气象站”。
4. **在保险授权里勾上地块和种类**：保险公司页 → 授权 → 指定单元里勾地块（或整个基地），数据种类按需开“读数和曲线”“设备”“天气”
   （“报告和检测资料”见 16.12）。地块还没有预警（第 4 期才有）：保险侧地块的“预警”这一类返回“不可用”，保险首页地块不会显示“预警中”。
5. **上线前用线上已有的雨量读数把“近 24 小时雨量”回算几次降雨过程，人工核对**（设计稿 §15 第 5 条）：挑最近几次有雨的日子，
   以只读方式取那段时间这个基地气象站测点的累计雨量读数（`iot.channel_ingest` 里指标 41117、来源 DEVICE、质量 GOOD 的行），
   按“相邻读数的增加量相加、读数变小按清零处理”手算，和页面上的“近 24 小时雨量”、报告里的日雨量对一遍。
   核对不过先别在保险授权里给保险公司开“天气”。

#### 16.11.4 回退：先回代码，再按 099 → 098 → 097 回库

第 1 期已上线时，**先 `systemctl stop huahai-farm-ai-reports`**，再把 API、`huahai-farm-ai-reports`、admin-web 切回上一个 release，
去掉本节 8 条 nginx 放行并 reload；然后才回库。**报告服务等 099 回退完再 `systemctl start huahai-farm-ai-reports`**：
099 还在时，旧报告引擎（第 1 期）也会把地块排进报告范围，却只按塘口处理，这时若有报告期结束，地块会以“无数据”的塘口
（整期无数据的严重提示）出现在发给保险公司的报告里（没有在本机验证过旧引擎加 099 的组合）。
097、098 只回代码不回库是安全的（旧代码不碰它们的对象）。

```bash
# 报告服务此时应已停止（见上）；099 回退后再启动它
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/099_ai_report_fields_down.sql
systemctl start huahai-farm-ai-reports   # 第 1 期已上线时
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/098_station_weather_rows_down.sql
# 097 回退前：先把登记在地块上的盒子移到塘口或作废登记（见下）
# 以 huahai_owner（或超级用户）执行下面所有语句：地块档案两张表强制行级安全，普通角色导出、计数都看不全
psql -X -d huahai_iot -Atc "SELECT (SELECT count(*) FROM farm.field_profiles), (SELECT count(*) FROM farm.field_profile_events), (SELECT count(*) FROM farm.crops WHERE NOT builtin OR status <> 'ACTIVE')"
# 三个数都是 0 → 直接执行最后的 097 回退；任何一个不是 0 → 097 回退会拒绝。要回退必须先问用户，同意丢掉这些数据后：
#   a) 导出备份（三份都要；确认文件非空、行数和上面的计数一致）
TS=$(date +%Y%m%d%H%M)
psql -X -d huahai_iot -Atc "COPY (SELECT p.*, c.name AS crop_name FROM farm.field_profiles p JOIN farm.crops c USING (crop_code)) TO STDOUT WITH CSV HEADER" > /root/field_profiles_$TS.csv
psql -X -d huahai_iot -Atc "COPY (SELECT * FROM farm.field_profile_events ORDER BY event_id) TO STDOUT WITH CSV HEADER" > /root/field_profile_events_$TS.csv
psql -X -d huahai_iot -Atc "COPY (SELECT * FROM farm.crops ORDER BY sort_order, crop_code) TO STDOUT WITH CSV HEADER" > /root/crops_$TS.csv
#   b) 清掉：修改记录和地块档案清空、后台新加的作物删掉、停用的内置作物恢复启用
psql -X -v ON_ERROR_STOP=1 -d huahai_iot -c "BEGIN; TRUNCATE farm.field_profile_events, farm.field_profiles; DELETE FROM farm.crops WHERE NOT builtin; UPDATE farm.crops SET status='ACTIVE' WHERE builtin AND status<>'ACTIVE'; COMMIT;"
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/097_field_device_context_down.sql
psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), to_regclass('farm.crops'), to_regclass('farm.field_profiles')"   # t | 空 | 空
```

- **099 回退**要以超级用户或 `huahai_owner` 执行（要改属主为 `huahai_owner` 的函数）；095 已回退时它拒绝执行（无事可做）。
  回退后已出的含地块的报告仍在、仍能看；只有地块、没有在用塘的基地不再出新报告。
- **097 回退会拒绝执行**的四种情形（都在同一个事务里检查，拒绝时什么都不改）：
  1. 执行角色既不是超级用户也没有 BYPASSRLS（守卫读的表都强制行级安全，普通角色看不全）——用 `huahai_owner`；
  2. 099 还在（有 097 之外的函数引用地块档案或作物清单）——先回退 099；
  3. 有盒子当前登记在地块上——先在后台把这些盒子移到塘口或作废登记，否则回退后它们会从设备登记的各个入口消失。报错信息里列了盒子编号；
  4. 还有要保留的数据：地块档案（`farm.field_profiles`）或修改记录（`farm.field_profile_events`）有任何一行，或作物清单里有后台新加的作物、
     有被停用的内置作物（重新执行 097 会把它恢复启用）。报错信息里写了档案和修改记录的条数、这些作物的编号和名字。
     **没有跳过开关**（照 094“还有 AI 报告文件”的先例）：确认不要这些数据时，按上面代码块里 a) 导出备份、b) 清掉，再重新执行 097 回退。
     清空用 `TRUNCATE`（修改记录只追加，逐行删除会被拒绝）；内置作物不能删，只把状态改回启用。
- 地块本身（`farm.production_units` 里 `unit_type='FIELD'` 的行）不删，回退后只是不能再登记设备、没有作物。
- 回退 097 后再执行 097：作物只剩内置四种、所有地块档案为空；要恢复时照备份的 CSV 重新在后台填（作物先在作物管理里加回来）。

#### 16.11.5 本地测试（发布前）

- 097、098、099 的迁移测试（`tests/farm/test_field_097_postgres.py`、`test_station_weather_098_postgres.py`、`test_ai_report_099_postgres.py`）
  要求本地专用测试库**停在 093**（077 底子上已提交 090–093，097 还没执行），每个用例在事务里执行迁移、结束整体回滚；`test_ai_report_099_postgres.py` 在事务里自己补上还没执行的 094、095、097。
  第 1 期的 094 / 095 / 096 迁移测试同样要停在 093 的库。
- 接口测试和贯通测试 `tests/farm/test_field_base_end_to_end_postgres.py` 要求 097、098、099 **已提交**在库里。两种要求相反，分两个库跑。
- 命令：`PYTHONPATH=.:tests/admin uv run --extra dev --extra documents pytest tests/farm/test_field_base_end_to_end_postgres.py -q -p no:cacheprovider`。

### 16.12 氮磷钾化验值：承保基地 AI 分析报告第 3 期（2026-12-05，2026-12-07 已上线）

平台管理员在后台“检测资料”里上传土壤化验单、样本选对应的地块后，系统从化验单里认出碱解氮、有效磷、速效钾三项（单位 mg/kg），
按全国第二次土壤普查养分分级给出分级和方向性提示；养殖公司的地块详情、保险大屏 / 小程序的地块（“报告和检测资料”这一类）、AI 分析报告里都有。
设计同上，计划 `docs/plans/INSURER_SOIL_NUTRIENTS_PHASE3_PLAN_20261205.md`，验收 `docs/plans/INSURER_SOIL_NUTRIENTS_PHASE3_ACCEPTANCE_20261205.md`。

**2026-12-07 已按本节在生产执行**（16.10–16.12 一次上线，记录见 `docs/operations/deploy-history.md`）。以后照本节操作时，换代码、改 nginx、上传小程序都是 L2 动作，每一步执行前都要用户明确同意。

#### 16.12.1 上线顺序

本期**没有数据库迁移**（迁移执行顺序同 16.10：090–093 已在生产 → 094–099）。顺序：**后端（API 进程和 `huahai-farm-ai-reports`）→ 网页（admin-web）→ 小程序**，要在第 2 期（097–098）上线之后；
报告里的氮磷钾要第 1 期和 099 也都上了。实际上本期和第 2 期是同一个后端 / 网页 release，和 16.11 一起换。

- **后端和网页必须一起换**（同 16.11.1）：检测资料的样本归属、报告中心都要后端返回的 `unit_type`。
- **新的保存规则**：地块的土壤化验，只要样本里有认得出的氮磷钾结果，正式保存（资料状态“直接引用”）时必须填采样日期、采样时间或报告日期中的一项，
  否则保存被拒，提示“地块的土壤化验要填采样日期或报告日期”（422）。停用状态的资料、塘口和批次的检测资料不受影响。
  两个保存入口（多样本和旧版单样本）都按这条。
- **报告里不列没有日期的化验单**：线上已有的、或由图片识别自动填进去、没有任何日期的地块化验单，不进报告的氮磷钾表，
  报告“数据说明”里写“有 N 份化验单未填采样日期，未列入本期”（只数填上日期后报告能用上的，“未检出”或单位不是 mg/kg 的不算）。
- **只开“报告和检测资料”也有氮磷钾**：保险授权没开“读数和曲线”、开了“报告和检测资料”时，报告的土壤一节只列氮磷钾化验值，
  不列探头数据，也不说“没有土壤读数”。
- 小程序在集成分支 `claude/mini-field-base-20261205` 上（和第 2 期同一支）。

#### 16.12.2 nginx 放行（边缘和中继两层都要加）

`deploy/farm/nginx-farm-route-map.conf.example` 的第一个 map `$huahai_farm_route_allowed`，**边缘和中继两层各加一次**，共 2 条：

- `GET /api/iot/farm/v1/organizations/{uuid}/units/{uuid}/soil-nutrients`（公司侧）；
- `GET /api/iot/farm/v1/insurer/units/{uuid}/soil-nutrients`（保险侧，归“报告和检测资料”）。

化验单原件的查看走已有的文件凭据路由（公司侧 `…/media/{uuid}/access-url` + `…/download`，保险侧 `…/insurer/units/{uuid}/media/{uuid}/access` +
`…/insurer/media/{uuid}/download`），不新增。各自 `nginx -t` 再 reload；未登录探测应得 401/403，不能是 404。

#### 16.12.3 回退

退回上一个后端和网页版本（并去掉上面 2 条 nginx 放行）即可，数据不用动：已经挂到地块的化验单留着，旧版本照常把它们当检测资料显示。
和 16.11 一起上线时，按 16.11.4 一起回退。

#### 16.12.4 上线后平台管理员要做的事

1. 在后台“检测资料”里上传土壤化验单，样本归属选对应的地块，填采样日期（或报告日期）。
2. 核对检测项目的名字和单位：三项要叫“碱解氮 / 水解性氮 / 速效氮”“有效磷 / 速效磷”“速效钾”之一，单位要是 mg/kg，
   系统才会显示成氮磷钾；认不出的（如以 P₂O₅、K₂O 计，或单位是 g/kg）留在化验单明细里，不显示成氮磷钾。
3. 在保险授权里给地块开“报告和检测资料”。没开这一类、没授权这块地、或这份化验单还关联了没授权的单元，保险公司都看不到。

### 16.13 首页提速（迁移 155，2026-12-24 已上线）

**2026-12-24 06:26（服务器时间）已在生产执行，后端随后发布**（PR #60、#61，main `99bd6d33`，release `farm-20261224-overview-speed`）。现在线上塘少，用时看不出差别；塘多时的效果只在本机假数据上量过。

保险公司首页要知道每口塘最后一次收到数据的时间，得把指标目录（代码里现有 57 项）全查一遍。`farm.overview_iot` 一次最多查 12 项，一家公司最多要查 12 次；每查一次都要把全公司的采集通道重新核对一遍，塘和盒子越多越慢。155 把一次的上限放宽到 100 项，首页改成一家公司查 2 次：读数一次、设备状态一次。页面内容不变。

顺带的变化在**提醒设置**页：全公司开启的指标超过 12 种（或一口塘的设置里列出超过 12 种）时，现在整次查询被数据库拒绝，每一项都误报“没有收到可用数据”；执行 155 后显示真实状态。

本机假数据量的用时，每口塘一台盒子：

| 能看的塘和地块 | 现在 | 只执行 154 | 只执行 155，发后端 | 都做 |
|---|---|---|---|---|
| 20 口塘（1 个基地） | 6.5 秒 | 1.7 秒 | 2.8 秒 | 1.0 秒 |
| 70 口塘（3 个基地） | 66.7 秒 | 5.9 秒 | 22.9 秒 | 3.1 秒 |
| 60 口塘加 10 块地（3 个基地） | 77.9 秒 | 8.3 秒 | 26.1 秒 | 3.5 秒 |

20 秒以内的量 2–3 次取最快，更慢的只量 1 次。发了后端、没执行 155 时和原来一样快。网页读数据最多等 45 秒：70 口塘时，现在的保险大屏不是慢，是打不开。

迁移只改 `farm.overview_iot_pre_collection_066(uuid[],uuid[],integer[])` 里的一个数字：取库里的原文，换掉再重建。属主、授权、`search_path` 不变，不建表、不改数据，不在历史契约里，可重复执行。执行前自己核对定义、属主和授权，和核对过的不一样就拒绝，什么都不改。工作台能选几项指标由接口自己限制（最多 12 项），不变。

属 **L2**：合并、执行迁移、发布都要用户同意。数据库命令用第 17 章定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。

- **先执行迁移，再发后端**（`huahai-iot-admin` 等照常重启；不改网页、小程序、nginx）。次序反了页面也不会错：没执行 155 的库不许一次查这么多，首页自己退回分批查，只是慢；数据库日志里，每次取首页、每家开了“设备状态”的公司会多一条 `RESOURCE_NOT_FOUND`（保险大屏每 60 秒取一次），不是故障。
- 和迁移 154（塘读数函数提速）互不依赖，先后随意。154 也还没执行的话两个一起做，备份和临时库只要一份。首页要快，两个都要。

**第 1 步：取文件**（照 32.1 第 1 步，目录 `/data/import/insurer-home-<日期>`），摘要和本机算的一致才继续：

```bash
git archive --format=tar <发布提交> sql/baseline/next/155_overview_metric_limit.sql \
  sql/baseline/next/rollback/155_overview_metric_limit_down.sql scripts/check_admin_startup.sh > insurer-home-<日期>.tar
```

**第 2 步：核对线上现状，备份，记契约。**

```bash
S=/data/import/insurer-home-<日期>
def155() { pgdb "$1" -Atc "SELECT md5(pg_get_functiondef(oid)), proowner::regrole, proacl FROM pg_proc WHERE oid='farm.overview_iot_pre_collection_066(uuid[],uuid[],integer[])'::regprocedure"; }
def155 huahai_iot
#  必须是 7f735cef37b18709a592a08e5a308c3b|huahai_farm_iot_read_owner|{huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}
#  不是就停：线上这个函数被别的改动动过。开头是 d1797d8b 说明 155 已执行过
B=/data/backups/huahai-insurer-home-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-155.dump" \
  && pgtoc < "$B/huahai_iot-before-155.dump" > "$B/huahai_iot-before-155.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-155.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 第一列必须是 t，记下第二列
bash "$S/scripts/check_admin_startup.sh" huahai_iot                                         # 记下输出
```

把备份完整路径记进部署记录。

**第 3 步：临时库演练，并用真实数据比两种查法。** 先照 26.2 确认 `huahai_iot_restore_test` 不存在或没人连着；恢复时**不加** `--no-owner --no-acl`，约 20 分钟。`compare.sql` 对每家公司的全部塘和地块，把指标一次查完和每 12 项一批各查一遍，有读数的行差一条就报错，只在临时库跑：

```bash
cat > "$S/compare.sql" <<'SQL'
DO $$
DECLARE r record; ids uuid[]; codes int[]; whole jsonb; parts jsonb; t timestamptz; t1 interval; t2 interval; n int; diff int;
BEGIN
  SELECT array_agg(code ORDER BY code) INTO codes FROM (SELECT code FROM iot.metric_definitions ORDER BY code LIMIT 100) d;
  RAISE NOTICE '登记的指标 % 项，比 % 项', (SELECT count(*) FROM iot.metric_definitions), cardinality(codes);
  FOR r IN SELECT m.organization_id AS org, min(m.user_id::text) AS actor FROM farm.company_memberships m
           WHERE m.status='ACTIVE' AND m.scope_mode='ALL_COMPANY' GROUP BY 1 ORDER BY 1 LOOP
    PERFORM set_config('farm.actor_id', r.actor, true), set_config('farm.organization_id', r.org::text, true);
    SELECT array_agg(unit_id ORDER BY unit_id) INTO ids FROM farm.production_units
      WHERE organization_id=r.org AND farm.can_read_unit(unit_id);
    CONTINUE WHEN ids IS NULL;
    t := clock_timestamp(); whole := farm.overview_iot(ids, '{}', codes)->'readings'; t1 := clock_timestamp() - t;
    t := clock_timestamp(); parts := '[]';
    FOR i IN 0 .. (cardinality(codes) - 1) / 12 LOOP
      parts := parts || (farm.overview_iot(ids, '{}', codes[i * 12 + 1 : i * 12 + 12])->'readings');
    END LOOP;
    t2 := clock_timestamp() - t;
    WITH a AS (SELECT x FROM jsonb_array_elements(whole) x WHERE x->>'observed_at' IS NOT NULL),
         b AS (SELECT x FROM jsonb_array_elements(parts) x WHERE x->>'observed_at' IS NOT NULL)
    SELECT (SELECT count(*) FROM a), (SELECT count(*) FROM (TABLE a EXCEPT ALL TABLE b) d) + (SELECT count(*) FROM (TABLE b EXCEPT ALL TABLE a) d) INTO n, diff;
    RAISE NOTICE '% % 口塘和地块 % 路有读数 不同 % 路 一次查 % 分批 %', r.org, cardinality(ids), n, diff, t1, t2;
    IF diff > 0 THEN RAISE EXCEPTION '两种查法不一样'; END IF;
  END LOOP;
END $$;
SQL
T=huahai_iot_restore_test; UP="$S/sql/baseline/next/155_overview_metric_limit.sql"; DOWN="$S/sql/baseline/next/rollback/155_overview_metric_limit_down.sql"
droptest() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" dropdb -U huahai_owner huahai_iot_restore_test'; }
created=; docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" createdb -U huahai_owner huahai_iot_restore_test' && created=1
[ -n "$created" ] && ( docker exec -i "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore --exit-on-error -U huahai_owner -d huahai_iot_restore_test' \
    < "$B/huahai_iot-before-155.dump" || exit 1
  pgdb $T -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  pgdb $T -qc "ANALYZE" || exit 1
  pgdb $T < "$UP" || exit 1
  pgdb $T < "$UP" || exit 1                                                  # 可重复执行
  pgdb $T < "$DOWN" || exit 1
  def155 $T | grep -q '^7f735cef' || exit 1                                  # 退回原文
  pgdb $T < "$UP" || exit 1
  def155 $T || exit 1
  pgdb $T < "$S/compare.sql" || exit 1                                       # 两种查法一样
  pgdb $T -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  bash "$S/scripts/check_admin_startup.sh" $T || exit 1
) && echo 演练全部通过; [ -n "$created" ] && droptest && echo 临时库已删      # 写在同一行才一定会执行到；建库失败说明库已存在，不碰它
```

没有打印“演练全部通过”就停，回报。没有打印“临时库已删”就按 26.2 查它还在不在：里面是整份线上数据。两次契约必须都是 `t`、指纹相同，并和第 2 步记下的一样；启动核对除库名外和第 2 步一样。有盒子的公司“有读数”不该是 0 路，是 0 说明没比到东西。

**第 4 步：用户同意后在生产执行**（单独粘贴这一段）：

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/155_overview_metric_limit.sql" || exit 1 ) && echo 生产执行完成
```

没有打印“生产执行完成”就停；锁等不到会整体回滚，什么都没改。执行后核对：

```bash
def155 huahai_iot                                                                           # 开头是 d1797d8b，后两列和第 2 步一样
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"    # 和第 2 步完全相同
bash "$S/scripts/check_admin_startup.sh" huahai_iot                                         # 和第 2 步一样
```

**第 5 步：发后端**（照 `deploy.py` 的常规流程，带 `--migrations-applied --l2-approved`）。发完用保险公司的账号打开首页和保险大屏：塘数、预警数、离线数、每口塘的读数和发布前一样。

**回退**：只退代码、只退迁移、两样都退都行，先后随意，数据不受影响。

```bash
python3 scripts/release/deploy.py rollback backend --name <短名> --date <发布日期>          # 退代码：先 dry-run，再加 --yes
( pgdb huahai_iot < "$S/sql/baseline/next/rollback/155_overview_metric_limit_down.sql" || exit 1 ) && echo 已回退   # 退迁移，不用重启服务
```

## 17. 锦鲤品相评分（迁移 048，2026-12-05，未上线）

锦鲤公司给一张鱼照片发起评分，后台一个评分进程（单元 `huahai-farm-koi-scoring`，全平台只起一个）跨公司领取排队的任务，
用模型包 `koi-rank-20261205` 算出品相分（0–99）和档位，写回数据库。设计 `docs/plans/KOI_SCORING_DESIGN_20261205.md`，
计划 `docs/plans/KOI_SCORING_PLAN_20261205.md`，模型对照记录 `docs/plans/KOI_SCORING_MODEL_PARITY_20261205.md`。

| 东西 | 位置 |
|---|---|
| 迁移 / 回退 | `sql/baseline/next/048_koi_photo_scores.sql` / `sql/baseline/next/rollback/048_koi_photo_scores_down.sql` |
| 单元 / 环境文件示例 | `deploy/farm/huahai-farm-koi-scoring.service.example` / `deploy/farm/farm-koi-scoring.env.example` |
| 评分环境依赖锁 | `deploy/koi-scoring/requirements.lock`（独立虚拟环境，不进平台 `pyproject.toml` / `uv.lock`） |
| 评分环境 | 物联网主机 `/data/huahai-koi-scoring/venv`（属主 root，其他用户只读） |
| 模型包 | 本机 `<本机模型包目录>/koi-rank-20261205/`（16 个文件，约 0.96 GB，不进 git）→ 物联网主机 `/data/huahai-koi-scoring/models/koi-rank-20261205/`（属主 root，`huahai-iot-admin` 只读） |
| nginx | `deploy/farm/nginx-farm-route-map.conf.example` 的两条：`POST …/koi/fish-photos/{uuid}/scores`、`GET …/koi/fish-photos/{uuid}/score` |

**评分单元不是平台发布的闸门。** 它在 `scripts/release/deploy.py` 里是**可选单元**（`OPTIONAL_UNITS`）：主机上装了它（且已有一份发布类 drop-in）时，
发布脚本给它写 drop-in、跟着切 release，切换和回滚后只 `systemctl try-restart --no-block`（没在跑就不启动）；它不进重启、核对、journal、failed 检查，
状态只写进摘要。没装时发布脚本当它不存在。回滚目标 release 里没有评分代码时，回滚脚本改为 `systemctl stop` 它。

**执行顺序：17.1 确认 → 17.2 备份 → 17.3 迁移 048 → 17.4 nginx → 17.5 发布平台代码（这时还没装评分单元）→ 17.6 评分环境 → 17.7 模型包 →
17.8 服务器实测（过关才继续）→ 17.9 装单元、人工启动 → 17.10 核对。** 以后的发布照常跑发布脚本（17.11）。

本节的数据库命令都在**物联网主机 root shell** 里执行，经 PostgreSQL 容器以 `huahai_owner` 连接（同 `deploy.py` 的契约检查），先定义：

```bash
PGC=huahai-iot-postgres-1
pgdb()   { local db="$1"; shift; docker exec -i -e PGOPTIONS='-c lock_timeout=5s' "$PGC" sh -c \
           'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec psql -X -U huahai_owner -v ON_ERROR_STOP=1 -d "$0" "$@"' "$db" "$@"; }
pgdump() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec pg_dump -Fc -U huahai_owner -d huahai_iot "$@"' pg_dump "$@"; }
pgtoc()  { docker exec -i "$PGC" pg_restore -l; }   # 从标准输入读 -Fc 备份，列目录
```

### 17.1 前提与确认点

- 本次改动属 **L2**（迁移、systemd 单元、nginx、`scripts/release/`，见 `docs/operations/release-tiers.md`）。推送、合并、上线都要用户另行同意。
- **执行迁移 048 之前、改 nginx 之前，各向用户确认一次**，得到同意再动；**启动评分单元（17.9）之前再确认一次**。
- 发布前核对线上 `RELEASE-SHA` 是 `origin/main` 的祖先（`deploy.py check` 也会查；不是祖先说明线上有 main 里没有的改动，先合进 main）：

  ```bash
  cat "$(systemctl show -p WorkingDirectory --value huahai-iot-admin)/RELEASE-SHA.txt"   # 物联网主机：线上提交号
  git fetch origin && git merge-base --is-ancestor <线上提交号> origin/main && echo 是祖先   # 本机仓库
  ```

- 核对 systemd 与 cgroup（物联网主机）：

  ```bash
  systemctl --version | head -n1        # 记下版本号
  stat -fc %T /sys/fs/cgroup            # cgroup2fs = cgroup v2；tmpfs = v1
  ```

  - 生产物联网主机是 **systemd 239**（见 `docs/STATION_REMOTE_ONBOARDING_20261014.md`）。
  - systemd **< 243** 不认 `OOMPolicy=`（单元加载时只告警、忽略），也不跟踪内核的内存超限查杀：模型子进程被杀时单元照常运行，
    主进程把这一张记失败、下一张前重新拉起子进程——正是想要的效果。（单元里 `OOMScoreAdjust=500` 让内核先杀评分进程，不殃及其他服务。）
  - systemd **< 242** 不认 `RestrictSUIDSGID=`，**< 247** 不认 `ProtectProc=`，单元文件里都只告警忽略（water-analysis 单元也一样）；
    但 `systemd-run -p` 遇到不认的属性会直接报错，所以 17.8 的 `SANDBOX` 按版本号才加 `RestrictSUIDSGID`。
  - systemd 239 的一次性单元（`systemd-run`）有已知怪癖：超时类属性的 0 不当“不限”，单元可能刚起就被停（站点远程接入时踩过，
    见上面那份文档）。17.8 / 17.9 的 `systemd-run` 不传任何超时属性；**先在测试环境跑一遍 17.8**，确认能跑完再上生产。
  - **cgroup v1** 上 `MemoryHigh=` 不生效（只有 v2 有），`MemoryMax=3G` 仍是硬上限；记下结果，写进部署记录。

### 17.2 备份

迁移前整库备份（物联网主机 root；备份文件由 root shell 写到 `/data/backups`，目录 700）：

```bash
B=/data/backups/huahai-koi-scoring-$(date +%Y%m%d)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-048.dump" \
  && pgtoc < "$B/huahai_iot-before-048.dump" > "$B/huahai_iot-before-048.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-048.toc") 行目录"
```

### 17.3 迁移 048（在平台代码之前）

048 只加两张新表（`farm.koi_photo_scores` 评分记录、`farm.koi_score_worker` 评分进程报到行）和四个函数
（`farm.koi_score_claim(text,boolean)` / `koi_score_finish(uuid,uuid,jsonb)` / `koi_score_beat(text,jsonb)` / `koi_score_service()`），
不改已有表、函数和授权，**不涉及历史投影函数指纹契约**。四个函数属主 `huahai_owner`、`SECURITY DEFINER`（同 061 AI 水质分析），
靠属主是超级用户跨公司读写；评分进程以系统任务身份（不带公司上下文）调用它们。可重复执行。

**048 必须在新代码之前**：新代码启动时检查评分表和 `farm.koi_score_service()`，缺了直接拒绝启动（`FARM_KOI_SCORE_CONTRACT_REQUIRED`），发布脚本会自动回滚。

迁移文件取自发布提交（例如本机 `git archive <发布提交> sql/baseline/next/048_koi_photo_scores.sql sql/baseline/next/rollback/048_koi_photo_scores_down.sql` 传到主机，下面记作目录 `$S`）。
先在备份恢复出的临时库上试跑（同第 12 节），再在生产执行：

```bash
pgdb huahai_iot_restore_test < "$S/sql/baseline/next/048_koi_photo_scores.sql"
pgdb huahai_iot < "$S/sql/baseline/next/048_koi_photo_scores.sql"
```

执行后核对（`pgdb huahai_iot -At <<'SQL'` … `SQL`）：

```sql
SELECT rolsuper FROM pg_roles WHERE rolname = 'huahai_owner';                                -- t（不是 t 就停）
SELECT to_regclass('farm.koi_photo_scores'), to_regclass('farm.koi_score_worker');            -- 两个都不为空
SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = 'farm.koi_photo_scores'::regclass;  -- t | t
SELECT count(*) FROM pg_policies WHERE schemaname = 'farm' AND tablename = 'koi_photo_scores';  -- 1（company_boundary）
-- 运行角色：评分记录表只能 SELECT、只能 INSERT 发起评分那 7 列（不能插状态 / 分数），报到行表没有任何权限，
-- 四个函数能执行；PUBLIC 不能执行
SELECT has_table_privilege('huahai_farm_runtime', 'farm.koi_photo_scores', 'SELECT'),          -- t
       has_table_privilege('huahai_farm_runtime', 'farm.koi_photo_scores', 'INSERT'),          -- f（只有列级）
       has_table_privilege('huahai_farm_runtime', 'farm.koi_photo_scores', 'UPDATE'),          -- f
       has_table_privilege('huahai_farm_runtime', 'farm.koi_score_worker', 'SELECT');          -- f
SELECT string_agg(column_name, ',' ORDER BY column_name) FROM information_schema.column_privileges
WHERE table_schema = 'farm' AND table_name = 'koi_photo_scores' AND grantee = 'huahai_farm_runtime'
  AND privilege_type = 'INSERT';  -- fish_id,length_cm,model_version,organization_id,photo_id,requested_by,variety
SELECT has_function_privilege('huahai_farm_runtime', 'farm.koi_score_claim(text,boolean)', 'EXECUTE'),       -- t
       has_function_privilege('huahai_farm_runtime', 'farm.koi_score_finish(uuid,uuid,jsonb)', 'EXECUTE'),   -- t
       has_function_privilege('huahai_farm_runtime', 'farm.koi_score_beat(text,jsonb)', 'EXECUTE'),          -- t
       has_function_privilege('huahai_farm_runtime', 'farm.koi_score_service()', 'EXECUTE'),                 -- t
       has_function_privilege('public', 'farm.koi_score_claim(text,boolean)', 'EXECUTE');                    -- f
SELECT p.proname, pg_get_userbyid(p.proowner), p.prosecdef FROM pg_proc p
WHERE p.pronamespace = 'farm'::regnamespace AND p.proname LIKE 'koi\_score\_%' ORDER BY 1;     -- 四行，都是 huahai_owner | t
SELECT farm._history_contract_ok();                                                            -- t（执行前后不变）
SELECT farm.koi_score_service();                                                               -- 空（评分进程还没报到过）
```

回退脚本 `rollback/048_koi_photo_scores_down.sql` 删四个函数和两张表，有安全闸：库里只要有任何评分记录就拒绝执行，报
“拒绝回退 048：库里已有锦鲤品相评分记录（farm.koi_photo_scores）……”，什么都不删。完整步骤见 17.12。

### 17.4 nginx 两层放行（先问用户）

`deploy/farm/nginx-farm-route-map.conf.example` 里的两条（`POST …/koi/fish-photos/{uuid}/scores`、`GET …/koi/fish-photos/{uuid}/score`）照原样加进**边缘与中继两层** `nginx-farm-route-map` 的**第一个** map `$huahai_farm_route_allowed`（各一次，不要放进 `$huahai_farm_admin_route_allowed`）。
两层分别 `nginx -t` 通过后再 reload；只加一层或放错 map，小程序调这两个接口都是 404。先加是无害的（旧代码对新路径返回 404）。

### 17.5 发布平台代码

按 `docs/operations/deploy-script.md` 发后端（这时主机上还没有评分单元，发布脚本的 `check` 会打印“可选单元 huahai-farm-koi-scoring：未安装，本次不管它”）：

```bash
python3 scripts/release/deploy.py check --migrations-applied --nginx-done --deploy-reviewed --l2-approved
python3 scripts/release/deploy.py backend --name koi-scoring          # dry-run，看清改动
python3 scripts/release/deploy.py backend --name koi-scoring --yes
```

发布后：鱼详情里 `scoring.available=false`，小程序不显示“品相评分”入口，发起评分返回 503 `KOI_SCORING_UNAVAILABLE`。下面各步都在这个线上 release 上做：

```bash
R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin); cat "$R/RELEASE-SHA.txt"   # 应是这次发布的提交
VPY=$(systemctl show -p ExecStart --value huahai-farm-water-analysis | grep -o '/[^ ;]*/bin/python' | head -n1)  # 平台环境的 python
```

### 17.6 评分环境（物联网主机，独立虚拟环境）

物联网主机不能上外网，但能访问阿里云内网 pip 镜像；边缘机能访问 `download.pytorch.org`。
**torch 与 torchvision 必须是同一对 CPU 版**（锁文件头部的要求）：在边缘机下载两个 CPU 版安装包传到主机；其余包走内网镜像，一律 `--no-deps`（版本全在锁文件里）。
环境用平台环境同一个 Python 3.12 解释器建（锁文件要求 Python ≥ 3.11；下载的安装包也按 3.12 选）。

1. 边缘机（root）：下载两个 CPU 版安装包（Python 3.12、manylinux x86_64，版本同锁文件），传到物联网主机 `huahai-ops` 家目录：

   ```bash
   W=~/koi-scoring-wheels; mkdir -p "$W"
   python3 -m pip download --no-deps --only-binary=:all: --python-version 3.12 --implementation cp --abi cp312 \
     --platform manylinux_2_28_x86_64 --index-url https://download.pytorch.org/whl/cpu -d "$W" \
     torch==2.7.1 torchvision==0.22.1
   ls -l "$W"; sha256sum "$W"/*.whl   # 两个文件，文件名都带 +cpu；没有 +cpu 就是带 CUDA 的版本，不要用
   ssh -i /etc/huahai-ops-ssh/id_ed25519 huahai-ops@<物联网主机> mkdir -p koi-scoring-wheels
   scp -i /etc/huahai-ops-ssh/id_ed25519 "$W"/*.whl huahai-ops@<物联网主机>:koi-scoring-wheels/
   ```

2. 物联网主机（root）：建环境，先装两个 CPU 版安装包，再按锁文件装其余包，最后核对：

   ```bash
   BASE=$("$VPY" -c 'import sys; print(sys.base_prefix + "/bin/python%d.%d" % sys.version_info[:2])'); "$BASE" -V   # 期望 Python 3.12.x
   K=/data/huahai-koi-scoring
   install -d -o root -g root -m 0755 "$K" "$K/wheels" "$K/models"
   install -o root -g root -m 0644 ~huahai-ops/koi-scoring-wheels/*.whl "$K/wheels/"
   sha256sum "$K"/wheels/*.whl          # 与边缘机上的一致
   umask 022
   "$BASE" -m venv "$K/venv"
   "$K/venv/bin/python" -m pip install --no-index --find-links "$K/wheels" --no-deps torch==2.7.1 torchvision==0.22.1
   "$K/venv/bin/python" -m pip install --no-deps --index-url http://mirrors.cloud.aliyuncs.com/pypi/simple/ \
     --trusted-host mirrors.cloud.aliyuncs.com -r "$R/deploy/koi-scoring/requirements.lock"
   "$K/venv/bin/python" -m pip check                    # 期望 No broken requirements found.
   "$K/venv/bin/python" -c 'import torch, torchvision, onnxruntime, timm; print(torch.__version__, torchvision.__version__)'
   # 期望 2.7.1+cpu 0.22.1+cpu
   chown -R root:root "$K/venv"; chmod -R go-w "$K/venv"
   ```

   锁文件里的 `torch==2.7.1` / `torchvision==0.22.1` 已由 CPU 版满足，按锁文件安装时不会再下载它们。

### 17.7 模型包（本机 → 边缘机 → 物联网主机，分片传）

```bash
# 本机：打包、分片（每片 100 MB），记下整包 sha256
cd <本机模型包目录>
COPYFILE_DISABLE=1 tar --no-mac-metadata -cf /tmp/koi-rank-20261205.tar koi-rank-20261205
shasum -a 256 /tmp/koi-rank-20261205.tar
cd /tmp && split -b 100m koi-rank-20261205.tar koi-rank-20261205.tar.part-
# 本机 → 边缘机（断了只重传那一片）
ssh -i ~/.ssh/aimaimai_deploy <边缘用户>@<边缘主机> mkdir -p koi-scoring-model
scp -i ~/.ssh/aimaimai_deploy /tmp/koi-rank-20261205.tar.part-* <边缘用户>@<边缘主机>:koi-scoring-model/
```

```bash
# 边缘机（root）→ 物联网主机 huahai-ops 家目录
ssh -i /etc/huahai-ops-ssh/id_ed25519 huahai-ops@<物联网主机> mkdir -p koi-scoring-model
scp -i /etc/huahai-ops-ssh/id_ed25519 ~<边缘用户>/koi-scoring-model/koi-rank-20261205.tar.part-* huahai-ops@<物联网主机>:koi-scoring-model/
```

物联网主机（root）拼回、核对整包 sha256、解开，再用 `manifest.json` **逐个文件核对 sha256**：

```bash
K=/data/huahai-koi-scoring; M=$K/models/koi-rank-20261205
cat ~huahai-ops/koi-scoring-model/koi-rank-20261205.tar.part-* > /root/koi-rank-20261205.tar
sha256sum /root/koi-rank-20261205.tar        # 与本机记下的一致
tar --no-same-owner -C "$K/models" -xf /root/koi-rank-20261205.tar
cd "$M" && find . -type f | wc -l            # 16
"$VPY" -c 'import json; [print(h + "  " + p) for p, h in json.load(open("manifest.json"))["files"].items()]' | sha256sum -c --strict
# 期望 15 行 OK（manifest.json 自己不在清单里）
chown -R root:huahai-iot-admin "$M"
find "$M" -type d -exec chmod 0750 {} +; find "$M" -type f -exec chmod 0640 {} +
rm /root/koi-rank-20261205.tar   # 本机 /tmp、边缘机和 huahai-ops 家目录里的分片也删掉
```

### 17.8 服务器实测（过关线，不过就停）

用评分环境直接跑模型子进程 `python -m huahai_koi_scoring.serve`，喂模型包 `samples/` 的 3 张照片（**不用生产数据**）。
用一次性的 `systemd-run` 服务跑，带上与单元相同的用户、沙箱和限额，沙箱不兼容（例如读不到模型目录）在这里就能暴露，不等到启动单元。
`PYTHONPATH` 指向线上 release 的 `src`（那里只有本项目的包，不会盖住评分环境里锁定的第三方包）。

```bash
# 物联网主机（root）。与单元相同的用户、沙箱、限额（下面 17.9 的检查也用它）
# 只放 systemd 239 就认的属性；RestrictSUIDSGID（242 起）按版本号才加。单元里的 ProtectProc（247）、OOMPolicy（243）这里不加。
SANDBOX=(-p User=huahai-iot-admin -p Group=huahai-iot-admin -p UMask=0077 -p NoNewPrivileges=yes
         -p PrivateTmp=yes -p PrivateDevices=yes -p ProtectSystem=strict -p ProtectHome=yes
         -p ProtectKernelTunables=yes -p ProtectKernelModules=yes -p ProtectControlGroups=yes
         -p LockPersonality=yes -p OOMScoreAdjust=500
         -p MemoryMax=3G -p CPUQuota=100% -p Nice=10 -p IOSchedulingClass=idle
         -p Environment=PYTHONDONTWRITEBYTECODE=1 -p Environment=OMP_NUM_THREADS=1 -p "Environment=PYTHONPATH=$R/src")
[ "$(systemctl --version | awk 'NR==1{print $2}')" -ge 242 ] && SANDBOX+=(-p RestrictSUIDSGID=yes)
K=/data/huahai-koi-scoring; M=$K/models/koi-rank-20261205; T=/root/koi-scoring-check-$(date +%Y%m%d); install -d -m 0700 "$T"
"$K/venv/bin/python" -c 'import json, sys; m = sys.argv[1]
for s in json.load(open(m + "/samples/samples.json")):
    print(json.dumps({"id": s["file"], "path": m + "/" + s["file"], "variety": s["variety"], "length_cm": s["length_cm"]}))' "$M" > "$T/requests.jsonl"
systemd-run --wait --pipe --quiet "${SANDBOX[@]}" \
  "$K/venv/bin/python" -c 'import resource, subprocess, sys, time
t = time.monotonic(); r = subprocess.run(sys.argv[1:])
print("总耗时 %.1f 秒，子进程内存峰值约 %d MB" % (time.monotonic() - t, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024), file=sys.stderr)
sys.exit(r.returncode)' "$K/venv/bin/python" -m huahai_koi_scoring.serve --model-dir "$M" \
  < "$T/requests.jsonl" > "$T/responses.jsonl" 2> "$T/serve.err"
cat "$T/responses.jsonl"; tail -n 3 "$T/serve.err"
```

逐项核对：

- 第一行 `{"ready": true, "model_version": "koi-rank-20261205", …}`，后面 3 行 `state` 都不是 `FAILED`。
- `raw_score` 与对照记录（`docs/plans/KOI_SCORING_MODEL_PARITY_20261205.md`“服务器实测对照”）**相差小于 0.05**：
  `samples/kohaku.jpg` 0.4009、`samples/sanke.jpg` 0.1160、`samples/showa.jpg` 0.6979（同为 CPU + ONNX，预期差 < 0.001）。
- 每张耗时看各行 `elapsed_ms`；内存峰值看 `serve.err` 最后一行——这是模型子进程的 `ru_maxrss`（常驻内存峰值，近似值，不含页缓存）。
  本机参考：加载约 15 秒、每张约 5.7 秒（最慢 7.3 秒）、峰值约 2.08 GB。
- **单张超过 90 秒，或内存峰值超过 2.6G（2600 MB）→ 停下回报用户，不装单元、不启动服务。** 子进程被 `MemoryMax` 杀掉（`responses.jsonl` 不足 4 行）同样算不过。

把三张的分数、耗时、峰值，以及 17.1 记下的 systemd 版本和 cgroup 版本记进部署记录。

### 17.9 装单元，人工启动（先问用户）

```bash
# 物联网主机（root）；示例文件取线上 release 里的
install -m 0644 "$R/deploy/farm/huahai-farm-koi-scoring.service.example" /etc/systemd/system/huahai-farm-koi-scoring.service
install -m 0600 -o huahai-iot-admin -g huahai-iot-admin "$R/deploy/farm/farm-koi-scoring.env.example" /etc/huahai-iot-admin/farm-koi-scoring.env
```

- 单元里 `ExecStart` 的 python 路径换成线上平台环境的（`$VPY`，即 water-analysis 单元里的那个）；其余照示例。
  示例里已有：`MemoryMax=3G`、`MemoryHigh=2600M`、`CPUQuota=100%`、`Nice=10`、`IOSchedulingClass=idle`、`KillMode=mixed`、`OOMPolicy=continue`、`OOMScoreAdjust=500`、`TimeoutStopSec=330s`、`RequiresMountsFor=/data`；
  唯一可写目录是 `StateDirectory=huahai-iot-admin`（0700，2026-12-08 为 AI 用量计量的本地留存目录 `HUAI_BILLING_SPOOL_DIR=/var/lib/huahai-iot-admin/billing-spool` 加入，见 20.9；变量本身来自 `farm-common.env`）；
  照片私有目录和 `/data/huahai-koi-scoring` 在 `ProtectSystem=strict` 下只读；不开 `MemoryDenyWriteExecute`（torch / onnxruntime 需要可执行内存映射）。
- 环境文件两行按示例：`HUAI_KOI_SCORING_PYTHON=/data/huahai-koi-scoring/venv/bin/python`、`HUAI_KOI_SCORING_MODEL_DIR=/data/huahai-koi-scoring/models/koi-rank-20261205`。
- 第一份 drop-in：复制 huahai-iot-admin 目录里排序最后的那份（同名、同内容，指向当前线上 release）。以后发布脚本靠它认出这个单元已装，跟着切 release：

  ```bash
  last=$(ls -1 /etc/systemd/system/huahai-iot-admin.service.d | grep '\.conf$' | LC_ALL=C sort | tail -n1)
  install -d -m 0755 /etc/systemd/system/huahai-farm-koi-scoring.service.d
  install -m 0644 "/etc/systemd/system/huahai-iot-admin.service.d/$last" "/etc/systemd/system/huahai-farm-koi-scoring.service.d/$last"
  cat "/etc/systemd/system/huahai-farm-koi-scoring.service.d/$last"   # 只有 [Service]、WorkingDirectory=、EnvironmentFile= 三行
  systemctl daemon-reload
  systemctl show -p WorkingDirectory --value huahai-farm-koi-scoring  # 等于 $R
  ```

- **不带 `--execute` 先跑一次检查**：同样用一次性服务、17.8 的 `SANDBOX`，环境文件交给 systemd 读（不用 bash 的 `.` 读环境文件）。
  只检查参数、数据库任务身份、评分 python 可执行、模型目录和 `manifest.json` 可读、`serve.py` 在，不拉起子进程、不领任务：

  ```bash
  E=/etc/huahai-iot-admin/farm-koi-scoring.env
  KPY=$(sed -n 's/^HUAI_KOI_SCORING_PYTHON=//p' "$E"); KDIR=$(sed -n 's/^HUAI_KOI_SCORING_MODEL_DIR=//p' "$E")
  systemd-run --wait --pipe --quiet "${SANDBOX[@]}" -p WorkingDirectory="$R" \
    -p EnvironmentFile=/etc/huahai-iot-admin/farm-common.env -p EnvironmentFile="$E" \
    "$VPY" -m huahai_iot_farm.koi_score_worker --scorer-python "$KPY" --model-dir "$KDIR"
  # 期望输出：运行参数、模型目录与数据库任务身份检查通过；没有拉起评分子进程，也没有领取任务
  ```

  输出别的（如“评分进程未启动或本轮失败；请核对运行配置与权限……”、某项路径问题）就停，修好再来。
  `systemd-run` 若不认某个 `-p` 属性（报 Unknown assignment），记下 17.1 的 systemd 版本，停下回报，不要改用 bash 读环境文件绕过；
  确认是沙箱属性（不是 `User=`、`MemoryMax=`、`EnvironmentFile=` 这类必需项）且该版本确实不支持时，经用户同意可从 `SANDBOX` 里去掉这一项再跑，
  并记进部署记录（装好的单元文件里照样保留，systemd 只告警忽略）。
- 用户同意后**人工启动**（开机自启，同时现在启动）：

  ```bash
  systemctl enable --now huahai-farm-koi-scoring
  ```

### 17.10 核对

```bash
systemctl is-active huahai-farm-koi-scoring                       # active
journalctl -u huahai-farm-koi-scoring -n 50 --no-pager            # 没有 Traceback / 报错
systemctl show -p MemoryCurrent,NRestarts huahai-farm-koi-scoring
pgdb huahai_iot -Atc "SELECT farm.koi_score_service()"            # 启动约半分钟后 "ready": true，model_version 为 koi-rank-20261205
systemctl status huahai-iot-admin huahai-farm-water-analysis --no-pager | head -n 30   # 其他单元照常
free -m                                                           # 评分单元常驻约 2 GB，看主机剩余内存
# 未登录调新接口：期望 401，不能是 404（404 说明 nginx 少一层或放错 map）
curl -s -o /dev/null -w '%{http_code}\n' -X POST "https://<农事接口域名>/api/iot/farm/v1/organizations/<公司编号>/koi/fish-photos/00000000-0000-0000-0000-000000000000/scores"
curl -s -o /dev/null -w '%{http_code}\n' "https://<农事接口域名>/api/iot/farm/v1/organizations/<公司编号>/koi/fish-photos/00000000-0000-0000-0000-000000000000/score"
```

另看一两分钟内其他单元的负载和内存（`top`、`systemctl status`），没有被挤占。小程序锦鲤公司的鱼详情出现“品相评分”入口。

### 17.11 以后的发布

- 照常跑发布脚本。它看到评分单元已装，就给它写 drop-in、切到新 release，然后 `try-restart --no-block`：在跑就换新代码重启，停着就不动。
  不等它重启完，也不核对它；摘要里有一行“可选单元 huahai-farm-koi-scoring：<状态>（只报告，不作为闸门）”，状态不是 active 时自己去看日志。
- 手上正有一张在评时，它停下要等这张评完（最长约 5 分钟，`TimeoutStopSec=330s`）；发布脚本不等它，期间新代码要等它停完才起来。
- **停用开关**：`systemctl disable --now huahai-farm-koi-scoring`。之后的发布只给它换 drop-in，不会把它拉起来；要恢复就再 `enable --now`。

### 17.12 回退

- **只下线评分**（最常用）：`systemctl disable --now huahai-farm-koi-scoring`。约 2 分钟后 `farm.koi_score_service()` 的 `ready` 变为 false，
  详情里 `scoring.available=false`，小程序不再显示“品相评分”入口，发起评分返回 503；**已有的分数仍能看**。不用改 nginx。
- **代码**：照常 `python3 scripts/release/deploy.py rollback backend --name <短名> --date <发布日期> --yes`。回滚目标 release 里有评分代码时评分单元 try-restart；
  没有时回滚脚本 `systemctl stop` 它（不 disable）。之后要长期回到旧代码，再 `systemctl disable huahai-farm-koi-scoring`，免得开机时拉起来。
  被 stop 后再发布含评分代码的版本，发布脚本只 try-restart，不会把它拉起来：发布后人工 `systemctl start huahai-farm-koi-scoring`（并按 17.10 核对）。
- **删表**（非必要不做；会永久丢掉全部评分结果）。前提：评分单元已停、代码已回到不含评分代码的 release（新代码在 048 回退后会拒绝启动）。
  整段在一个 `set -e` 的子 shell 里跑：`PGC` / `pgdb` 没定义、`$S` 下没有回退脚本、备份目录建不出来、备份失败、备份读不出目录、
  数不出行数，都会在 DELETE 之前停下；DELETE 前打印行数并要人工输入 `yes`。DELETE 之后只用到开头已核对过的变量和文件：

  ```bash
  (
  set -euo pipefail
  : "${PGC:?先按本节开头定义 PGC、pgdb、pgdump、pgtoc}"; declare -F pgdb pgdump pgtoc > /dev/null
  DOWN="${S:?先按 17.3 把迁移文件传到主机并设好 S}/sql/baseline/next/rollback/048_koi_photo_scores_down.sql"
  [ -f "$DOWN" ] || { echo "回退脚本不存在：$DOWN（按 17.3 从发布提交取出）" >&2; exit 1; }
  B=/data/backups/huahai-koi-scoring-rollback-$(date +%Y%m%d-%H%M)
  install -d -m 0700 "$B"
  [ "$(pgdb huahai_iot -Atc "SELECT rolsuper FROM pg_roles WHERE rolname = 'huahai_owner'")" = t ]   # 超级用户才不受 RLS 限制
  pgdump -t farm.koi_photo_scores > "$B/koi_photo_scores.dump"
  pgtoc < "$B/koi_photo_scores.dump" > "$B/koi_photo_scores.toc"
  grep -q 'TABLE DATA farm koi_photo_scores' "$B/koi_photo_scores.toc"
  n=$(pgdb huahai_iot -Atc 'SELECT count(*) FROM farm.koi_photo_scores'); [ -n "$n" ]   # 数不出来就停
  echo "备份：$B/koi_photo_scores.dump；评分记录 $n 行"
  read -r -p "确认清空以上评分记录并回退 048？输入 yes：" ok; [ "$ok" = yes ]
  pgdb huahai_iot -c "DELETE FROM farm.koi_photo_scores"
  pgdb huahai_iot < "$DOWN"
  pgdb huahai_iot -Atc "SELECT to_regclass('farm.koi_photo_scores'), to_regprocedure('farm.koi_score_service()')"   # 两个都空
  )
  ```

  不清空就跑回退脚本，它会拒绝并报“拒绝回退 048：库里已有锦鲤品相评分记录”，什么都不删。删表后再把单元文件、环境文件和 drop-in 目录移走、`daemon-reload`（发布脚本看不到它就当没装）。
- 评分环境和模型包留在 `/data/huahai-koi-scoring` 不影响其他服务，确定不再用时再删。

### 17.13 以后换模型

新模型包放进新目录（例如 `/data/huahai-koi-scoring/models/<新版本号>/`，按 17.7 传、核对 sha256、设属主和权限），按 17.8 用新目录实测过关，
改 `/etc/huahai-iot-admin/farm-koi-scoring.env` 的 `HUAI_KOI_SCORING_MODEL_DIR`（改前留 `.bak`），`systemctl restart huahai-farm-koi-scoring`，再按 17.10 核对 `model_version`。
**旧分数保留**（每条记录带自己的模型版本号）；旧模型目录确认不再回退后再删。依赖版本要变时，另建一个评分环境目录再切，不在原环境上升级。

## 18. 病虫害拍照识别（迁移 090–092，2026-12-06 已上线，07:54 开关已打开）

用户在知识库页上传 1～3 张照片，后台识别进程 `huahai-farm-kb-recognition` 请百炼视觉模型从所选品种的知识库里挑条目；
记录、人工判断对错、每次模型调用的用量与费用都存库。设计 `docs/plans/KB_AI_RECOGNITION_DESIGN_20261205.md`，
三端接口约定 `docs/plans/KB_AI_RECOGNITION_API_CONTRACT_20261205.md`，后端计划 `docs/plans/KB_AI_RECOGNITION_PLAN_BACKEND_20261205.md`。

迁移、权限、systemd、nginx 都属 L2：**执行迁移前、改 nginx 前、打开开关前各要用户明确同意**。

| 迁移 | 内容 | 回退 |
|---|---|---|
| `090_kb_recognition.sql` | 四张表 `farm.kb_recognition_jobs` / `kb_recognition_images` / `kb_recognition_reviews` / `model_usage_records`（FORCE RLS，运行角色无表权限）；上传用途加 `KB_RECOGNITION`；建任务、读取、判断、照片可见函数 | `rollback/090_kb_recognition_down.sql`（**有数据安全闸**，见 18.6） |
| `092_kb_recognition_queue.sql` | 识别进程的认领 `farm.kb_recognition_claim`、状态迁移 `farm.kb_recognition_transition`（同一事务写用量）、导出读取 `farm.kb_recognition_export_rows` | `rollback/092_kb_recognition_queue_down.sql`（只删三个函数，不动数据） |
| `091_kb_recognition_permissions.sql` | 两个权限项“AI 识别病虫害”（`kb_recognition.create`）、“判断识别结果”（`kb_recognition.review`）及职责默认；系统任务账号显式拒绝这两项 | `rollback/091_kb_recognition_permissions_down.sql`（只删权限，不碰识别数据） |
| `093_kb_recognition_koi.sql`（2026-12-06 已上线，见 18.9） | 品种加「锦鲤」`koi`：品种 CHECK 加 `koi`；`farm.kb_recognition_create` / `farm.kb_recognition_retry` 只在锦鲤公司（`farm.company_business_type() = 'KOI'`）放行 `koi`，否则 `KB_RECOGNITION_SPECIES_INVALID`；签名、授权不变 | `rollback/093_kb_recognition_koi_down.sql`（**库里已有锦鲤识别记录就拒绝回退**，数据不动，见 18.9） |

全部可重复执行。

### 18.1 迁移：先备份，再按 090 → 092 → 091 执行，然后才换代码

**数据库先于代码。** 新代码的农事启动检查（`runtime.py` 启动必需函数清单）要求 090、092 的十个函数都在且 `huahai_farm_runtime` 可执行，
缺了启动即失败（`FARM_IOT_READ_CONTRACT_REQUIRED`）——和 15.2 一样，`huahai-iot-admin` 与全部农事任务单元都会起不来。旧代码不碰这些对象，所以可以提前执行。

1. **备份**：按第 11 节做一次全库逻辑备份并核对 SHA-256，**把备份文件的完整路径记进部署记录**（090 一旦有数据，回退只能靠它，见 18.6）。
2. 以 huahai_owner 执行（顺序固定 090 → 092 → 091）：

```bash
for f in 090_kb_recognition 092_kb_recognition_queue 091_kb_recognition_permissions; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/$f.sql || break
done
```

3. 执行后核对（以 huahai_owner，两条都必须是 `t`）：

```sql
SELECT bool_and(to_regprocedure(f) IS NOT NULL AND has_function_privilege('huahai_farm_runtime', f, 'EXECUTE'))
FROM unnest(ARRAY[
  'farm.kb_recognition_member()',
  'farm.kb_recognition_create(uuid,text,uuid,text,text,text,jsonb,text)',
  'farm.kb_recognition_retry(text,uuid,uuid,text,text,text)',
  'farm.kb_recognition_get(text,uuid)',
  'farm.kb_recognition_list(text,boolean,jsonb,jsonb,integer)',
  'farm.kb_recognition_add_review(text,uuid,uuid,text,jsonb,text)',
  'farm.kb_recognition_asset_visible(text,uuid)',
  'farm.kb_recognition_claim(text[])',
  'farm.kb_recognition_transition(uuid,uuid,text,jsonb)',
  'farm.kb_recognition_export_rows(uuid,timestamp with time zone,timestamp with time zone)']) AS f;
SELECT count(*) = 2 FROM farm.permission_items WHERE item_key IN ('kb_recognition', 'kb_recognition_review');
```

### 18.2 配置：两个 env 文件 + 密钥文件

**（1）`/etc/huahai-iot-admin/farm-api.env`（API 进程）加四行**（示例 `deploy/farm/farm-api.env.example`）：

```bash
HUAI_KB_RECOGNITION_ENABLED=false
HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED=false
HUAI_KB_RECOGNITION_MODEL=qwen3.8-flash
HUAI_KB_RECOGNITION_FALLBACK_MODEL=
```

**（2）`/etc/huahai-iot-admin/farm-kb-recognition.env`（识别进程）**：从示例复制（`sudo install -m 0600 -o huahai-iot-admin -g huahai-iot-admin deploy/farm/farm-kb-recognition.env.example /etc/huahai-iot-admin/farm-kb-recognition.env`，同 `farm-market-export.env`），填：

- `HUAI_FARM_TASK_INTERVAL_SECONDS=1`（每秒看一次队列）；
- `HUAI_KB_RECOGNITION_PRICES`：单价 JSON（元/百万 token），**开启时必填且必须含主模型**；示例文件里有设计 §5-22 的预置价，填前与百炼当前价目核对；
- 两个开关先保持 `false`；`HUAI_KB_RECOGNITION_MODEL` / `HUAI_KB_RECOGNITION_FALLBACK_MODEL` 见下。

**主模型、后备模型两个文件必须一致**（任务建时按 API 进程的配置冻结主 / 后备模型，识别进程按自己的配置和单价执行；
只有任务冻结的后备**等于识别进程自己配置的后备**且有单价时才自动换，不一致就不换）。核对：

```bash
sudo grep -h '^HUAI_KB_RECOGNITION_\(MODEL\|FALLBACK_MODEL\)=' /etc/huahai-iot-admin/farm-api.env /etc/huahai-iot-admin/farm-kb-recognition.env
# 两个 MODEL 行相同、两个 FALLBACK_MODEL 行相同
```

**后备模型：在服务器上实调确认可用之前，`HUAI_KB_RECOGNITION_FALLBACK_MODEL=` 留空（= 不自动换）。** 注意是“写这一行、值为空”，
不能删掉这一行（变量不存在时代码默认 `qwen4-35b-a3b`，会被冻结进任务）。识别进程这一行留空时一律不换，
即使任务里冻结了 `qwen4-35b-a3b`、单价示例里也有它的价。确认可用后两个文件同时改成 `qwen4-35b-a3b` 并重启两个单元。

“自动换后备”规则（设计 §4-16、§7.3）：

- 只有一种自动再调用：**主模型的请求已经发出、但没拿到合格结果**（超时、出错、进程被杀后被清扫、返回不合格）→ 记录回到排队、`attempt_no=2`，用后备模型调**一次**；
  后备也失败就是终态。一条记录最多 2 次调用，同一个模型绝不调两次。
- 主模型给出合格结果（包括“库里没有”`NO_MATCH`、“看不清”`UNCLEAR`）不换；发出前失败（权限变化、照片校验、知识库、密钥）不换。
- **任务冻结的后备必须等于识别进程配置的 `HUAI_KB_RECOGNITION_FALLBACK_MODEL`（非空），且在 `HUAI_KB_RECOGNITION_PRICES` 里有单价**，否则不自动换（日志一条 warning）；后备必须在白名单内且不同于主模型，否则启动即报错。
- 整体换模型仍然只靠改两个文件后重启 API 与识别进程。

**（3）百炼连接与密钥**：沿用 `HUAI_SENSOR_VISION_{API,ENDPOINT,ALLOWED_ORIGIN,KEY_FILE}`（`API=bailian`、北京百炼 endpoint）。
API 进程从原 admin env 读取，识别进程从 `farm-common.env` 读取，两边都要有；开关打开时缺任何一项进程启动即报错。
密钥文件沿用 `HUAI_SENSOR_VISION_KEY_FILE`，生产是 `/etc/huahai-iot-admin/farm-vision.key`（`0600`，属主 huahai-iot-admin）。
**密钥不复制到别处、不放进任何 env 文件、不提交仓库**；只核对权限，不要 `cat`：

```bash
sudo stat -c '%a %U' /etc/huahai-iot-admin/farm-vision.key    # 期望 600 huahai-iot-admin
```

### 18.3 安装 systemd 单元

从 `deploy/farm/huahai-farm-kb-recognition.service.example` 安装为 `/etc/systemd/system/huahai-farm-kb-recognition.service`
（读 `farm-common.env` + `farm-kb-recognition.env`，服务用户 huahai-iot-admin）。开关关着时进程空转：不认领任务、不报错、不调模型（开关只在进程启动时读，改了要重启）。

发布脚本 `scripts/release/deploy.py` 把它列为**可选单元**（`OPTIONAL_UNITS`，与锦鲤评分相同，见 `docs/operations/deploy-script.md`“可选单元”）：
装了且有发布类 drop-in 才跟着切 release，切换后只 `try-restart --no-block`（在跑就重启、停着不动），不作为发布或回滚的闸门。
所以照线上 admin 的最后一个发布 drop-in 给它建一份初始 drop-in（只含 `WorkingDirectory=` 与 `EnvironmentFile=`），**只装不启动**
（线上旧代码没有 `kb-recognition` 任务，启动会崩溃循环）：

```bash
sudo install -m 0644 deploy/farm/huahai-farm-kb-recognition.service.example /etc/systemd/system/huahai-farm-kb-recognition.service
sudo install -d -m 0755 /etc/systemd/system/huahai-farm-kb-recognition.service.d
last=$(ls -1 /etc/systemd/system/huahai-iot-admin.service.d | grep '\.conf$' | LC_ALL=C sort | tail -n1)
sudo cat "/etc/systemd/system/huahai-iot-admin.service.d/$last"   # 确认只有 [Service] / WorkingDirectory= / EnvironmentFile=
sudo install -m 0644 "/etc/systemd/system/huahai-iot-admin.service.d/$last" "/etc/systemd/system/huahai-farm-kb-recognition.service.d/$last"
sudo systemctl daemon-reload
```

`deploy.py backend` 换上含识别代码的 release 后，单元仍是停着的（`try-restart` 不会拉起它），再人工启动：

```bash
sudo systemctl enable --now huahai-farm-kb-recognition   # 开关关着时空转
sudo journalctl -u huahai-farm-kb-recognition -n 30 --no-pager
```

以后的发布照常跑脚本，摘要里有一行“可选单元 huahai-farm-kb-recognition：<状态>（只报告，不作为闸门）”，不是 active 时自己看日志。
**停用开关**：`systemctl disable --now huahai-farm-kb-recognition`，之后的发布只换 drop-in、不会拉起它。
回滚到没有 `src/huahai_iot_farm/kb_recognition_worker.py` 的 release 时，脚本对它执行 `systemctl stop`（不作为闸门）。

### 18.4 nginx

农事 route map 示例 `deploy/farm/nginx-farm-route-map.conf.example` 已含 6 条新路由（`GET …/kb-recognition-jobs`、`GET …/kb-recognition-jobs/{uuid}`、`GET …/kb-recognition/config`、
`POST …/kb-recognition-jobs`、`POST …/kb-recognition-jobs/{uuid}/retry`、`POST …/kb-recognition-jobs/{uuid}/reviews`），都在第一个 map `$huahai_farm_route_allowed` 里。
**边缘、中继两层各自引入的 route map 都要同步**，两层分别 `nginx -t` 通过后 reload。先加白名单无害（旧代码对新路径返回 404）。
同步后未登录探测这 6 条应得 401/403，不能是 404。

### 18.5 上线顺序与打开开关

1. 18.1 迁移 → 18.2 配置（开关 `false`）→ 18.3 装单元 → 18.4 nginx；
2. **后端**：`deploy.py backend` 换代码（识别单元作为可选单元跟着切 drop-in），然后 18.3 末尾人工 `enable --now` 识别单元（开关关着）；
3. **网页**（admin-web）；
4. **小程序**；
5. 用户同意后**打开开关**：`farm-api.env` 与 `farm-kb-recognition.env` **两个文件都要**把 `HUAI_KB_RECOGNITION_ENABLED` 和 `HUAI_KB_RECOGNITION_EXTERNAL_PROCESSING_APPROVED` 改为 `true`，然后

```bash
sudo systemctl restart huahai-iot-admin huahai-farm-kb-recognition
sudo journalctl -u huahai-farm-kb-recognition -n 50 --no-pager   # 不应有 Traceback / ValueError
```

只开一边不行：API 开、识别进程关 → 记录一直排队；API 关 → 发起识别返回 503 `KB_RECOGNITION_DISABLED`。

### 18.6 回退

- **只停用功能**：两个文件的开关改回 `false`，重启 `huahai-iot-admin huahai-farm-kb-recognition`。已有记录、照片、用量都保留。
- **回退代码**：`deploy.py rollback backend` 回到不含识别代码的 release 时，脚本会对 `huahai-farm-kb-recognition` 执行 `systemctl stop`（见 18.3）；
  要它重启后也不起来就再 `systemctl disable huahai-farm-kb-recognition`。手动回滚同样先停它（`docs/operations/deploy-script.md`“手动回滚”）。nginx 的 6 条可留可删（留着时旧代码返回 404）。
- **回退迁移：先回代码，再回库**（反过来新代码会因启动检查全部起不来）。先回 091、092，再回 090：

```bash
for f in 091_kb_recognition_permissions 092_kb_recognition_queue 090_kb_recognition; do
  PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/rollback/${f}_down.sql || break
done
```

- **090 回退有数据安全闸**：四张表（含 `model_usage_records`）任一有行、或 `farm.media_assets` 有 `KB_RECOGNITION` 照片，就报“拒绝回退 090”并整体回滚。
  识别记录、判断和用量表都只追加（改、删被触发器拒绝），**上线后一旦有数据，想回到 090 之前只能用 18.1 第 1 步记下的库备份恢复**（会丢掉备份之后全库的新数据，须用户另行批准）。
  只想下线功能时回 091、092 就够了，090 留着。
- **094（承保基地 AI 分析报告，16.10）在库里时不能直接回 090**：先按 16.11.4、16.10.4 回退 099–094，再回 090。否则 090 的回退会把上传用途检查里的 `AI_REPORT_INSURER` / `AI_REPORT_COMPANY` 删掉（已有 AI 报告文件时在 `ADD CONSTRAINT` 失败、整体回滚）。

### 18.7 用量查询（只读，平台运维）

每次真正发出的模型调用在 `farm.model_usage_records` 里恰好一行（`feature_code='KB_RECOGNITION'`，`source_id` = 识别记录，`attempt_no` 1 = 主模型、2 = 自动换的后备）。
表开了 FORCE RLS，用 **huahai_owner** 在 psql 里执行（只读查询）：

```sql
SELECT o.name                                                        AS company,
       to_char(u.created_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM')  AS month,
       u.model,
       count(*)                                          AS calls,             -- 调用次数
       count(*) FILTER (WHERE u.attempt_no = 2)          AS fallback_calls,    -- 其中自动换后备的次数
       sum(u.input_tokens)                               AS input_tokens,
       sum(u.output_tokens)                              AS output_tokens,
       sum(u.cost_yuan)                                  AS cost_yuan,
       count(*) FILTER (WHERE u.outcome <> 'SUCCEEDED')  AS not_succeeded,     -- 结果未知 / 失败
       count(*) FILTER (WHERE u.cost_yuan IS NULL)       AS cost_unknown       -- token 未知、费用没算出
FROM farm.model_usage_records u
JOIN iot.organizations o ON o.organization_id = u.organization_id
WHERE u.feature_code = 'KB_RECOGNITION'
GROUP BY 1, 2, 3
ORDER BY 2 DESC, 1, 3;
```

- `not_succeeded`、`cost_unknown` 的含义是**结果未知、token 未知，不等于没调用**：请求可能已经发出并被百炼计费（例如超时、进程被杀）。
  这些行的 `sum` 不含它们的费用，与百炼账单对账时要单独看。
- 只查某家公司或某个月：在 `WHERE` 里加 `AND u.organization_id = '<公司UUID>'` 或 `AND u.created_at >= '<YYYY-MM-01>'::date`。

### 18.8 训练数据导出

`src/huahai_iot_farm/kb_recognition_export.py`：导出某公司北京时间 `[--since, --until]`（含当天）里**已判断**的记录，输出原图 + `labels.jsonl`（不含人名、手机号、备注）。
导出按 evaluate 任务的方式启动（不外呼、不读模型密钥、不需要单价），**只需 `farm-common.env`**。以服务用户、用线上 release 的代码执行，`--out` 必须是**不存在或空的新目录**：

```bash
R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin)
sudo -u huahai-iot-admin bash -c 'set -a; . /etc/huahai-iot-admin/farm-common.env; set +a; cd "$1"; \
  PYTHONPATH="$1/src" exec /opt/huahai-iot-platform/.venv/bin/python -m huahai_iot_farm.kb_recognition_export \
    --company <公司UUID> --since 2026-12-01 --until 2026-12-31 \
    --out /var/lib/huahai-iot-admin/kb-export-<日期>' kb-export "$R"
# 成功打印“导出完成：N 组”；目录权限 0700
```

**导出物含客户照片**：只经加密渠道取走，不发群、不进仓库；**用完立即删除**服务器上的导出目录（`sudo rm -rf /var/lib/huahai-iot-admin/kb-export-<日期>`）和取走的副本。

### 18.9 加锦鲤品种（093，2026-12-06 已上线）

识别品种加「锦鲤」（键 `koi`），只给锦鲤公司。设计 `docs/plans/KB_AI_RECOGNITION_KOI_DESIGN_20261206.md`，计划 `docs/plans/KB_AI_RECOGNITION_KOI_PLAN_20261206.md`。
执行迁移、换代码、上传小程序前都要用户明确同意（L2）。不动识别开关、不改 nginx、不换模型。

**顺序：备份 → 093 → 后端 → 网页 → 小程序。**

1. **备份**：按第 11 节做一次全库逻辑备份并核对 SHA-256，备份文件完整路径记进部署记录。
2. 以 huahai_owner 执行 093（可重复执行）。**093 可以在旧代码运行时提前执行**：旧代码不会发 `koi`，两个函数签名和授权都不变，旧代码照常工作。

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f sql/baseline/next/093_kb_recognition_koi.sql
```

3. 执行后核对（以 huahai_owner，必须是 `t`）：

```sql
SELECT pg_get_constraintdef(oid) LIKE '%koi%'
FROM pg_constraint
WHERE conrelid = 'farm.kb_recognition_jobs'::regclass AND conname = 'kb_recognition_jobs_species_key_check';
```

4. 后端（`deploy.py backend`）→ 网页（admin-web）→ 小程序。
   后端发布后看发布摘要里识别进程（`huahai-farm-kb-recognition`）那一行确认已重启；没重启成功的话，新提交的锦鲤任务会被旧进程标成“知识库不可用”。
5. 上线后在服务器上用锦鲤快照实调一次模型（用 `kb_recognition_knowledge.snapshot("koi")` 生成提示词，照开开关前的实调做法），确认能返回合格结果，再用锦鲤公司账号在小程序真机走一遍。

**回退**：先回代码，再回库。`rollback/093_kb_recognition_koi_down.sql` 把品种 CHECK 恢复成 6 个值、两个函数恢复成 090 原文。
**回退闸门**：`farm.kb_recognition_jobs` 里只要有一条 `species_key = 'koi'` 的记录，回退就报“093 回退被拒绝：库里已有锦鲤识别记录”并整体回滚、数据不动——
这些记录是训练数据，不能删。此时想下线锦鲤只需回退代码（回退到的旧代码不给锦鲤选项，093 留着无害；还在排队的锦鲤任务会被旧识别进程标为“知识库不可用”）；确需回到 093 之前只能用第 1 步的备份恢复或与负责人确认处理办法。

## 19. 锦鲤月度养殖报告（迁移 102，2026-12-08，已上线：服务器 2026-12-09 00:30 CST）

每家锦鲤公司在北京时间每月 1 日 06:00 以后自动出上个月的养殖报告 PDF（一个月只出一次、不重新生成），
由已有的例行任务 `koi-routine`（10.19）每轮末尾调 `koi_monthly_worker.run_once` 生成；公司负责人和全公司范围的场长 / 公司管理员在小程序锦鲤首页「月度报告」里看。
设计 `docs/plans/KOI_MONTHLY_REPORT_DESIGN_20261208.md`，计划 `docs/plans/KOI_MONTHLY_REPORT_PLAN_20261208.md`，
本机验收 `docs/plans/KOI_MONTHLY_REPORT_ACCEPTANCE_20261208.md`。

| 东西 | 位置 |
|---|---|
| 迁移 / 回退 | `sql/baseline/next/102_koi_monthly_reports.sql` / `sql/baseline/next/rollback/102_koi_monthly_reports_down.sql` |
| nginx | `deploy/farm/nginx-farm-route-map.conf.example` 的一条：`GET …/organizations/{uuid}/koi/monthly-reports`（文件走已有的 `media/{uuid}/access-url` 和 `download`） |
| 例行任务 | `deploy/farm/huahai-farm-koi-routine.service.example` + `farm-koi-routine.env.example`（单元不变，只是多做一件事） |
| 重出某月 | `scripts/koi_monthly_report_reset.py` |

本次属 **L2**（迁移、nginx）。推送、合并、执行迁移、改 nginx、上线各要用户另行同意。

### 19.1 顺序

**确认 → 全库备份 → 迁移 102 → nginx（边缘、中继两层）→ 发布平台代码（API 与 `koi-routine` 都重启）→ 冒烟。** 迁移必须在代码之前：
新代码启动时核对 `farm.koi_monthly_reports`（`runtime.py` 的必需表清单，缺则 `FARM_MIGRATION_CONTRACT_REQUIRED` 启动失败，同 042 / 044 的做法）。

1. 备份：同 17.2 的写法，文件名改成 `huahai_iot-before-102.dump`。
2. 迁移（以 `huahai_owner`，命令同 17.3 的 `pgdb`）：

   ```bash
   pgdb huahai_iot < sql/baseline/next/102_koi_monthly_reports.sql
   ```

   核对：

   ```sql
   SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid='farm.koi_monthly_reports'::regclass;  -- t | t
   SELECT pg_get_constraintdef(oid) LIKE '%KOI_MONTHLY_REPORT%' FROM pg_constraint
    WHERE conname='media_assets_upload_purpose_check';                                                     -- t
   SELECT has_table_privilege('huahai_farm_runtime','farm.koi_monthly_reports','DELETE');                  -- f
   ```

3. nginx：把示例里那一行照原样加进**边缘与中继两层** `nginx-farm-route-map` 的**第一个** map `$huahai_farm_route_allowed`
   （各一次，不要放进 `$huahai_farm_admin_route_allowed`），两层分别 `nginx -t` 通过后 reload。先加白名单无害（旧代码对新路径返回 404）。
   **漏了这一行，小程序拿不到 200，入口一直不显示。**
4. 发布平台代码（`scripts/release/deploy.py`），确认 API 与 `huahai-farm-koi-routine` 都已重启到新 release：

   ```bash
   systemctl restart huahai-farm-koi-routine   # 发布脚本没重启它时手动重启
   ```

5. **`koi-routine` 必须能拿到私有文件目录**：PDF 写在 `HUAI_FARM_PRIVATE_STORAGE_ROOT`（单元从 `farm-common.env` 读，和 API 同一服务用户、同一目录，
   API 才读得到文件）。没配这个变量时生成任务直接跳过（不领任务、不报错、不出报告）；目录若迁到 `/data`（10.23.2），
   单元的 drop-in 要加 `ReadWritePaths=`（见单元示例里的注释）。

### 19.2 冒烟

- 上线当月不会出报告（只在每月 1 日 06:00 以后出上个月的）。上线后先确认：
  - `journalctl -u huahai-farm-koi-routine` 里没有 `锦鲤月度报告这一轮出错` / `锦鲤月报领任务失败`；
  - 用锦鲤公司负责人账号调 `GET /api/iot/farm/v1/organizations/{公司}/koi/monthly-reports` 得 200（`items` 为空也算对）；
    养殖员账号得 404。
- 下一个 1 日 06:10 以后再看：`SELECT organization_id, month, state, attempts, error FROM farm.koi_monthly_reports ORDER BY month DESC;`
  每家锦鲤公司一行，`READY` 或 `EMPTY`；`QUEUED` 带 `error` 的是在排重试（30 分钟、1、2、4 小时，第 5 次停在 `FAILED`）。
  用负责人账号在小程序打开一份，看中文字体是否正常（字体不嵌入，靠手机系统字体）。

### 19.3 重出某月

只能重置**当前应出的那个月**（北京时间本月 1 日 06:00 以后的上个月）；别的月份退出码 3、什么都不改；没有这一行退出码 1。
必须用**平台虚拟环境的 Python** 跑（脚本要导入 `huahai_iot_farm`，系统自带的 python3 导入不了），在 `koi-routine` 单元的同一工作目录里执行，DSN 只从文件读：

```bash
cd /opt/huahai-iot-platform
/opt/huahai-iot-platform/.venv/bin/python scripts/koi_monthly_report_reset.py \
  --dsn-file <属主 DSN 文件> --organization <公司 uuid> --month YYYY-MM
```

重置后行回到 `QUEUED`、次数清零，下一轮 `koi-routine`（最多 10 分钟）重新生成。原文件登记改成 `FAILED`，接口不再给它；
**旧 PDF 文件留在私有目录里不删**（文件名就是原文件编号，脚本输出里有），确认新报告已出后可手动删掉。

### 19.4 回退

先回代码（停用后 `koi-routine` 不再排队 / 生成月报，列表接口和下载不再读月报），nginx 那一行可留着（旧代码答 404），最后才回库：

```bash
pgdb huahai_iot < sql/baseline/next/rollback/102_koi_monthly_reports_down.sql
```

回退脚本在表里还有报告、或还有 `KOI_MONTHLY_REPORT` 文件登记时拒绝执行：确认不要这些报告时先导出备份、清掉行和文件登记（私有目录里的 PDF 一并删），再执行。
只想停掉月报而保留数据时，只回代码即可（表留着无害）。

### 19.5 已知限制

- 水质曲线和统计取的是**这口池现在绑定的那一路探头**；月中换过探头的池，换之前那一路的读数不进本月报告。
- 氨氮、亚硝酸盐、余氯在快照和 PDF 里保留 3 位小数（计划约定 B 写的是 2 位），预警读数同样按指标取位。

## 20. AI 用量计量（收费系统第一期，迁移 110–112，2026-12-09 已上线）

平台上每一次大模型调用（拍照识别、质量报告解读、锦鲤每日摘要、锦鲤品相评分、AI 分析报告、塘口地图、传感器说明书识别；检测报告识别的代码也已接好）
都向一个只听本机的收费服务（单元 `huahai-billing`，端口 **8096**）报一次“放行”和一次“用量”，收费服务按登记的模型单价算出成本存库；
平台后台新增“AI 用量与成本”页（经 8081 转发）。**本期只计量，不拦截、不扣费**：`authorize` 永远放行；收费服务连不上、超时、出错时模型调用照常进行，
用量先落到调用进程的本地留存目录，恢复后补报，同一笔只算一次。
设计 `docs/plans/AI_BILLING_DESIGN_20261208.md`，计划 `docs/plans/AI_BILLING_PHASE1_PLAN_20261208.md`，接入说明 `docs/plans/AI_BILLING_API_CONTRACT_20261208.md`。

### 20.1 东西和位置

| 东西 | 位置 |
|---|---|
| 迁移 / 回退 | `sql/baseline/next/110_billing_core.sql`、`112_koi_score_claim_unit.sql`、`111_billing_import_kb_history.sql`；回退在 `sql/baseline/next/rollback/` 下同名 `_down.sql` |
| 收费服务代码 | `src/huahai_billing/`（入口 `huahai_billing.app:create_billing_app`，客户端 `huahai_billing.client`，计量包装 `huahai_billing.meter`） |
| 单元 / 环境文件示例 | `deploy/billing/huahai-billing.service.example` / `deploy/billing/billing.env.example` |
| 系统用户 / 配置目录 | `huahai-billing` / `/etc/huahai-billing`（0700）：`billing.env`、`postgres.dsn`、`postgres.password` |
| 数据库角色 | 迁移建 `huahai_billing_service`（NOLOGIN，只有 billing 区 USAGE 和 8 个接口函数的 EXECUTE，没有表权限）；登录账号 `huahai_billing_login` 由 20.5 单独建 |
| 调用方令牌 | `/etc/huahai-iot-admin/billing-meter.token`（农事各进程）、`/etc/huahai-iot-admin/billing-admin.token`（8081）、`/var/lib/huahai-sensor-config/document/billing-meter.token`（说明书识别） |
| 本地留存目录 | 农事各进程 `/var/lib/huahai-iot-admin/billing-spool`；说明书识别 `/var/lib/huahai-document-worker/billing-spool` |
| nginx | `deploy/nginx-admin-route-map.conf.example` 里 `billing/` 开头的 6 条（`$huahai_admin_route_allowed`） |

`huahai-billing` 在 `scripts/release/deploy.py` 里是**可选单元**（`OPTIONAL_UNITS`，与锦鲤评分、拍照识别相同）：主机上装了且有一份发布类 drop-in 才跟着切 release，
切换后只 `try-restart --no-block`，不作为发布或回滚的闸门；回滚目标 release 里没有 `src/huahai_billing/app.py` 时，脚本对它执行 `systemctl stop`。

**执行顺序：20.2 确认 → 20.3 备份 → 20.4 迁移 110、112、111 → 20.5 数据库登录账号 → 20.6 系统用户与目录 → 20.7 令牌登记 →
20.11 nginx → 20.10 发布平台代码和网页 → 20.8 装单元、启动收费服务 → 20.9 给调用方加环境变量并逐个重启 → 20.12 核对（含 111 再执行一次）。**
（20.11 要在 20.10 之前：发布脚本的 `check --nginx-done` 表示两层 nginx 都已加好；先加白名单无害，旧代码对新路径返回 404。
20.8 要用含收费代码的 release，所以排在 20.10 之后。20.5、20.6 时线上还是旧 release，**所用的脚本和样例都取自 `$S`**（发布提交的归档），不取线上 release。）

本节的数据库命令都在**物联网主机 root shell** 里执行，经 PostgreSQL 容器以 `huahai_owner` 连接（定义同第 17 章开头）：

```bash
PGC=huahai-iot-postgres-1
pgdb()   { local db="$1"; shift; docker exec -i -e PGOPTIONS='-c lock_timeout=5s' "$PGC" sh -c \
           'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec psql -X -U huahai_owner -v ON_ERROR_STOP=1 -d "$0" "$@"' "$db" "$@"; }
pgdump() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec pg_dump -Fc -U huahai_owner -d huahai_iot "$@"' pg_dump "$@"; }
pgtoc()  { docker exec -i "$PGC" pg_restore -l; }
```

### 20.2 前提与确认点

- 本次改动属 **L2**（迁移、新数据库账号、新 systemd 单元、各进程环境变量、nginx、`scripts/release/`，见 `docs/operations/release-tiers.md`）。
  **本章每一步（20.3–20.12，以及 20.13 的回退和 20.14 的改价）执行前都要用户当次明确同意**，一步的同意不延续到下一步；推送、合并 main 也要另行同意。
  这些步骤只由运维在主机上执行，开发代理不连生产、不代为执行。
- 发布前核对线上 `RELEASE-SHA` 是 `origin/main` 的祖先（同 17.1）。
- **主机负载已满**（2 核，负载长期约 2.2）：单元里已限 `MemoryMax=256M`、`CPUQuota=50%`、`Nice=5`、单 worker。上线后和每次重启后看
  `systemctl status huahai-billing --no-pager` 的 Memory 和 CPU，以及 `top` 里其他服务没有被挤占；内存接近上限或 CPU 长时间顶满就停下回报。
- 8096 端口未被占用：`ss -ltnp | grep ':8096 '` 应无输出。

### 20.3 备份

迁移前整库备份（同 17.2 的做法），**把备份文件完整路径记进部署记录**：

```bash
B=/data/backups/huahai-billing-$(date +%Y%m%d)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-110.dump" \
  && pgtoc < "$B/huahai_iot-before-110.dump" > "$B/huahai_iot-before-110.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-110.toc") 行目录"
```

### 20.4 迁移：110 → 112 → 111（在平台代码之前）

- **110** 建 billing 区（表、8 个接口函数、`billing.register_caller`、初始数据：8 个功能、`qwen3.8-flash` 一档价格）和角色 `huahai_billing_service`（NOLOGIN）。
  不引用 farm / iot 的任何对象，不改现有表和函数，**不涉及历史投影函数指纹契约**。接口函数的第一个参数是调用方令牌的 sha256 十六进制；
  `billing.register_caller(caller, system, scope, token_sha256)` 不授权给任何角色，**只有属主能调**（20.7 用）。`usage_records.caller_code` 不设外键（历史导入行是 `migration-111`）。
- **112** 改 `farm.koi_score_claim(text,boolean)` 的返回值，多 `fish_id`、`unit_id` 两个键（鱼当前所在的池）；签名、属主、授权不变，旧评分代码照常工作。前置：048 已执行。
- **111** 把 `farm.model_usage_records` 里的拍照识别历史用量导入 `billing.usage_records`（`imported=true`，按调用编号 `ON CONFLICT DO NOTHING`，可重复执行）。
  前置：090、110 已执行。**切换完成后（20.12）再执行一次**，补齐 20.4 到调用方开始计量之间新增的拍照识别记录。

本章要用的仓库文件都取自发布提交（同 17.3），本机打包传到主机，解开的目录下面记作 `$S`：

```bash
# 本机仓库
git archive --format=tar <发布提交> sql/baseline/next scripts/provision_sensor_database_login.py deploy/billing src > billing-<日期>.tar
# 传到物联网主机后（root）
S=/data/import/billing-<日期>; install -d -m 0700 "$S" && tar -xf billing-<日期>.tar -C "$S"
```

**第一步：在备份恢复出的临时库上试跑**（同第 12 节），顺序固定；任何一个失败立即停止、整段以非 0 退出（`pgdb` 带 `-v ON_ERROR_STOP=1`，SQL 出错时 psql 返回非 0）：

```bash
( for f in 110_billing_core 112_koi_score_claim_unit 111_billing_import_kb_history; do
    pgdb huahai_iot_restore_test < "$S/sql/baseline/next/$f.sql" || exit 1
  done ) && echo 试跑全部通过
```

**试跑没有打印“试跑全部通过”就停**，回报，不要往下执行生产。111 的输出见下面的“111 跳过行”。

**第二步：试跑通过、用户同意后在生产执行**（单独粘贴这一段）：

```bash
( for f in 110_billing_core 112_koi_score_claim_unit 111_billing_import_kb_history; do
    pgdb huahai_iot < "$S/sql/baseline/next/$f.sql" || exit 1
  done ) && echo 生产执行完成
```

**111 跳过行**：111 遇到不合 billing 字段格式的历史行（模型名、编号格式不对，token 为负，成本超范围等）不导入，整批照常提交，
同时打印 `WARNING:  111：跳过 N 行不合 billing 字段格式的拍照识别历史用量……` 并列出前 20 个编号；结尾的 `NOTICE` 报“新导入 / 已存在 / 跳过”各多少行。
**读 111 的输出：出现“跳过”WARNING（跳过行数不为 0）就停**，把列出的编号对应的 `farm.model_usage_records` 行人工核对后再决定（原行仍在原表，不受影响）。
线上预期一行都不跳过。

执行后核对（`pgdb huahai_iot -At <<'SQL'` … `SQL`）：

```sql
SELECT to_regnamespace('billing') IS NOT NULL;                                              -- t
SELECT rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = 'huahai_billing_service';    -- f | f
SELECT has_function_privilege('huahai_billing_service', 'billing.record_usage(text,jsonb)', 'EXECUTE'),               -- t
       has_function_privilege('huahai_billing_service', 'billing.register_caller(text,text,text,text)', 'EXECUTE'),  -- f
       has_table_privilege('huahai_billing_service', 'billing.usage_records', 'SELECT');                              -- f
SELECT count(*) FROM billing.features WHERE system_code = 'IOT';                            -- 8
SELECT count(*) FROM billing.usage_records WHERE imported;                                   -- 等于 farm.model_usage_records 里 KB_RECOGNITION 的行数（111 跳过了 N 行时少 N）
SELECT count(*) FROM farm.model_usage_records WHERE feature_code = 'KB_RECOGNITION';
SELECT farm._history_contract_ok();                                                          -- t（执行前后不变）
```

### 20.5 建数据库登录账号

用 `scripts/provision_sensor_database_login.py --service billing`：建 `huahai_billing_login`（LOGIN，只继承 `huahai_billing_service`，不授超级、建库、建角色、复制、BYPASSRLS），
不改已有账号的口令，口令以 SCRAM 校验值发给数据库。**先不加 `--apply` 看一遍**（应输出 `READY_NOT_APPLIED`），用户同意后再加 `--apply`（`CONFIGURED_NOT_STARTED`）。

```bash
install -d -m 0700 /etc/huahai-billing      # 20.6 建用户后再改属主
( umask 077; openssl rand -hex 32 | tr -d '\n' > /etc/huahai-billing/postgres.password )   # 口令只进这个文件
# 线上 release 还是旧代码（脚本里没有 billing），所以脚本和 PYTHONPATH 都用 $S（20.4 解开的发布提交）
cd "$S" && PYTHONPATH="$S/src" /opt/huahai-iot-platform/.venv/bin/python scripts/provision_sensor_database_login.py --service billing \
  --dsn 'host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_owner' --password-file <huahai_owner 口令文件（主机上的 Docker secret 文件）> \
  --expected-database huahai_iot --service-password-file /etc/huahai-billing/postgres.password
# 看过输出、用户同意后，同一条命令末尾加 --apply 再跑一次
```

（`--dsn` 是连接串本身、不带口令，口令只从 `--password-file` 读；python 路径若和线上平台环境不同，换成 `huahai-iot-admin` 单元 `ExecStart` 里的那个。）口令文件最终是 `0600`、属主 `huahai-billing`（20.6）。
**不要 `cat` 口令文件，不要把口令贴进聊天、工单、提交。**

### 20.6 系统用户与目录

```bash
useradd --system --no-create-home --home-dir /nonexistent --shell /sbin/nologin huahai-billing
chown huahai-billing:huahai-billing /etc/huahai-billing && chmod 0700 /etc/huahai-billing
chown huahai-billing:huahai-billing /etc/huahai-billing/postgres.password && chmod 0600 /etc/huahai-billing/postgres.password
# DSN 文件：不带口令，user 必须是 huahai_billing_login
( umask 077; printf 'host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_billing_login connect_timeout=3\n' > /etc/huahai-billing/postgres.dsn )
chown huahai-billing:huahai-billing /etc/huahai-billing/postgres.dsn
install -m 0600 -o huahai-billing -g huahai-billing "$S/deploy/billing/billing.env.example" /etc/huahai-billing/billing.env   # 取自 $S，线上旧 release 里没有
stat -c '%a %U %n' /etc/huahai-billing /etc/huahai-billing/*    # 目录 700，文件都是 600，属主都是 huahai-billing
```

### 20.7 生成调用方令牌并登记

每个调用方一个令牌：`openssl rand -hex 32` 写成 0600 的文件（属主是**读它的那个进程的用户**，客户端只认属主本人的 0600 文件），
`sha256sum` 取哈希（**去掉换行后再算**，客户端读令牌时会去掉首尾空白），以属主身份执行 `SELECT billing.register_caller('<名>','IOT','<METER|ADMIN>','<哈希>')`。
METER 令牌不能调管理接口（返回 403）；ADMIN 令牌只能调管理接口（放行和记用量返回 403），只发给 8081。重复登记同一个名字会换成新哈希（用于换令牌）。

本期登记三个：

| 调用方 | scope | 令牌文件 | 文件属主 |
|---|---|---|---|
| `iot-farm` | `METER` | `/etc/huahai-iot-admin/billing-meter.token` | `huahai-iot-admin` |
| `iot-admin-api` | `ADMIN` | `/etc/huahai-iot-admin/billing-admin.token` | `huahai-iot-admin` |
| `iot-document-worker` | `METER` | `/var/lib/huahai-sensor-config/document/billing-meter.token` | 说明书识别进程的用户（`huahai-document-worker`） |

```bash
reg() {   # 用法：reg <调用方> <METER|ADMIN> <令牌文件> <文件属主>
  ( umask 077; openssl rand -hex 32 | tr -d '\n' > "$3" ) && chown "$4:$4" "$3" && chmod 0600 "$3" || return 1
  local h; h=$(tr -d '\n' < "$3" | sha256sum | cut -d' ' -f1)
  # 哈希经标准输入交给 psql（不放进命令行参数，`ps` 里看不到）；heredoc 不加引号，$h 在这里展开
  pgdb huahai_iot -v c="$1" -v s="$2" <<SQL
\set h '$h'
SELECT billing.register_caller(:'c', 'IOT', :'s', :'h');
SQL
}
reg iot-farm            METER /etc/huahai-iot-admin/billing-meter.token     huahai-iot-admin
reg iot-admin-api       ADMIN /etc/huahai-iot-admin/billing-admin.token     huahai-iot-admin
reg iot-document-worker METER /var/lib/huahai-sensor-config/document/billing-meter.token huahai-document-worker
pgdb huahai_iot -Atc "SELECT caller_code, system_code, scope, enabled FROM billing.callers ORDER BY 1"   # 三行，都是 IOT、enabled=t
```

**令牌和哈希都不要贴进聊天、工单、提交**，也不要 `cat` 令牌文件；只核对权限：`stat -c '%a %U %n' <令牌文件>`（`600 <属主>`）。

### 20.8 装单元、建第一份 drop-in、启动收费服务

在 20.10 把含收费代码的 release 发上线之后做。先重新取线上 release（这时应是新发布的那个）：

```bash
R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin); cat "$R/RELEASE-SHA.txt"   # 应是这次发布的提交
test -f "$R/src/huahai_billing/app.py" || echo "线上 release 没有收费代码，停"
install -m 0644 "$R/deploy/billing/huahai-billing.service.example" /etc/systemd/system/huahai-billing.service
# ExecStart 里的 uvicorn 路径若和线上平台环境不同，换成 huahai-iot-admin 单元 ExecStart 里的那个；其余照示例
last=$(ls -1 /etc/systemd/system/huahai-iot-admin.service.d | grep '\.conf$' | LC_ALL=C sort | tail -n1)
cat "/etc/systemd/system/huahai-iot-admin.service.d/$last"   # 只有 [Service]、WorkingDirectory=、EnvironmentFile= 三行
install -d -m 0755 /etc/systemd/system/huahai-billing.service.d
install -m 0644 "/etc/systemd/system/huahai-iot-admin.service.d/$last" "/etc/systemd/system/huahai-billing.service.d/$last"
systemctl daemon-reload
systemctl show -p WorkingDirectory --value huahai-billing    # 等于 $R
systemctl enable --now huahai-billing
curl -s 127.0.0.1:8096/v1/health                             # {"ok":true}
systemctl status huahai-billing --no-pager | head -n 15      # active；看 Memory / CPU
journalctl -u huahai-billing -n 30 --no-pager                # 没有 Traceback
```

再用 ADMIN 令牌验一次数据库连通（令牌经标准输入交给 curl，不出现在命令行参数里）：

```bash
printf 'header = "Authorization: Bearer %s"\n' "$(cat /etc/huahai-iot-admin/billing-admin.token)" \
  | curl -s -K - 127.0.0.1:8096/v1/admin/models | head -c 300; echo   # 有 items，qwen3.8-flash 带价格
```

返回 503 `BILLING_UNAVAILABLE` 说明连不上数据库：查 DSN 文件、口令文件属主与权限、20.5 是否 `--apply`、PostgreSQL 的 `pg_hba.conf` 是否放行这个登录名。

以后的发布照常跑发布脚本，摘要里有一行“可选单元 huahai-billing：<状态>（只报告，不作为闸门）”，不是 active 时自己看日志。

### 20.9 给调用方加环境变量并逐个重启

三个变量（“共用约定 D”）：`HUAI_BILLING_URL`（必须形如 `http://127.0.0.1:<端口>`，**不设就不计量**）、`HUAI_BILLING_TOKEN_FILE`、`HUAI_BILLING_SPOOL_DIR`（绝对路径、进程可写）。
改每个文件前留 `.bak`，每改一处重启对应进程、看日志，再做下一处。

1. **农事**：`/etc/huahai-iot-admin/farm-common.env`（一处管所有农事进程，含锦鲤评分；示例 `deploy/farm/farm-common.env.example` 末尾三行）：

   ```bash
   HUAI_BILLING_URL=http://127.0.0.1:8096
   HUAI_BILLING_TOKEN_FILE=/etc/huahai-iot-admin/billing-meter.token
   HUAI_BILLING_SPOOL_DIR=/var/lib/huahai-iot-admin/billing-spool
   ```

   农事任务单元本来就有 `StateDirectory=huahai-iot-admin`。锦鲤评分进程也读 `farm-common.env`，用同一个留存目录 `/var/lib/huahai-iot-admin/billing-spool`。
   **线上锦鲤评分单元是按旧示例装的，没有可写目录**（新示例已加 `StateDirectory=huahai-iot-admin`、0700）：给它加一份 drop-in（或按新示例 `deploy/farm/huahai-farm-koi-scoring.service.example` 改单元文件）：

   ```bash
   install -d -m 0755 /etc/systemd/system/huahai-farm-koi-scoring.service.d
   printf '[Service]\nStateDirectory=huahai-iot-admin\nStateDirectoryMode=0700\n' > /etc/systemd/system/huahai-farm-koi-scoring.service.d/billing-spool.conf
   systemctl daemon-reload
   ```

   然后逐个重启农事任务单元（`huahai-farm-kb-recognition`、`huahai-farm-ai-reports`、`huahai-farm-pond-map`、`huahai-farm-koi-routine`、质量报告实例、`huahai-farm-koi-scoring` 等在跑的），
   每个重启后 `journalctl -u <单元> -n 30 --no-pager` 不应有 `billing disabled: invalid configuration`（有就是令牌文件属主 / 权限 / 地址写错，计量没开但业务照常）。
   这份 drop-in 叫 `billing-spool.conf`（以 `b` 开头，排在发布类 `z…` drop-in 之前）：发布脚本只看目录里排序最后的那份，不能起成 `z` 开头的名字。

2. **8081**：`/etc/huahai-iot-admin/admin.env`（仓库里没有这个文件的样例），加两行（**要么都设要么都不设**；都不设时收费页面的接口返回 503）：

   ```bash
   HUAI_ADMIN_BILLING_URL=http://127.0.0.1:8096
   HUAI_ADMIN_BILLING_TOKEN_FILE=/etc/huahai-iot-admin/billing-admin.token
   ```

   8081 调收费服务的超时是 10 秒；不做就绪检查——收费服务**没起来**不影响 8081 启动。
   这两个变量**配错也不会让 8081 起不来**：只设一个、地址不是 `http://127.0.0.1:<端口>`，或令牌文件读不了 / 不合格（属主不是 8081 的运行用户、权限不是 0600、
   内容长度不对、路径不存在）时，8081 照常启动，只在日志记一条 `admin billing disabled`（不含令牌内容和路径），收费页面的接口返回 503，其余后台功能不受影响。
   所以重启后要看 `journalctl -u huahai-iot-admin -n 50 --no-pager | grep 'admin billing disabled'` 应为空；重启前先核对：

   ```bash
   stat -c '%a %U' /etc/huahai-iot-admin/billing-admin.token                                   # 600 huahai-iot-admin（8081 的运行用户）
   runuser -u huahai-iot-admin -- test -r /etc/huahai-iot-admin/billing-admin.token && echo 可读
   grep -c '^HUAI_ADMIN_BILLING_' /etc/huahai-iot-admin/admin.env                              # 2
   ```

   然后 `systemctl restart huahai-iot-admin`，`curl -s -o /dev/null -w '%{http_code}\n' 127.0.0.1:8081/healthz` 应为 200。
   **不是 200 就立即恢复**：`cp -p /etc/huahai-iot-admin/admin.env.bak /etc/huahai-iot-admin/admin.env && systemctl restart huahai-iot-admin`，再看 healthz，之后查 `journalctl -u huahai-iot-admin -n 50 --no-pager`。

3. **说明书识别**（**2026-12-09 上线时没有做这一步，见下面的说明**）：`/etc/huahai-sensor-config/document-worker.env`（示例 `deploy/sensor-config/document-worker.env.example`）加三行：

   ```bash
   HUAI_BILLING_URL=http://127.0.0.1:8096
   HUAI_BILLING_TOKEN_FILE=/var/lib/huahai-sensor-config/document/billing-meter.token
   HUAI_BILLING_SPOOL_DIR=/var/lib/huahai-document-worker/billing-spool
   ```

   说明书识别单元原来没有可写目录，加 drop-in：

   ```bash
   install -d -m 0755 /etc/systemd/system/huahai-document-worker.service.d
   printf '[Service]\nStateDirectory=huahai-document-worker\nStateDirectoryMode=0700\n' > /etc/systemd/system/huahai-document-worker.service.d/billing-spool.conf
   systemctl daemon-reload && systemctl restart huahai-document-worker
   ```

   **线上现状（2026-12-09）**：`huahai-document-worker` 的工作目录是 `/opt/huahai-iot-platform`（旧代码，不归发布脚本管，里面没有 `huahai_billing`），
   所以上线时没有给它加变量，说明书识别暂时不计量。它的令牌已经登记，放在该进程存放其他凭据的目录 `/var/lib/huahai-sensor-config/document/`
   （`/etc/huahai-sensor-config` 属 root、0700，这个进程读不到，令牌不能放那里）。示例文件 `deploy/sensor-config/document-worker.env.example` 里令牌那一行的路径以本节为准（示例文件下次改 `deploy/` 时一并更正）。等这个进程换到含收费代码的版本后再做本步。

**检测报告出口本期不动**：线上跑的是旧代码、没有真实调用，不给它加变量、不建令牌。

### 20.10 发布平台代码和网页

按 `docs/operations/deploy-script.md` 发后端和网页（这时主机上还没有 `huahai-billing` 单元，`check` 会打印“可选单元 huahai-billing：未安装，本次不管它”）：

```bash
python3 scripts/release/deploy.py check --migrations-applied --nginx-done --deploy-reviewed --l2-approved
python3 scripts/release/deploy.py backend --name ai-billing          # dry-run，看清改动
python3 scripts/release/deploy.py backend --name ai-billing --yes
```

网页（admin-web）照常发布。新代码在调用方没配 `HUAI_BILLING_URL` 时完全不计量（等同本期之前的行为），所以先发代码、后配变量是安全的。

### 20.11 nginx 两层各加 6 条路由

照 15.2 的做法：`deploy/nginx-admin-route-map.conf.example` 里 `billing/` 开头的 6 条（紧跟 `crops` 那几行）照原样加进**边缘与 IoT 两台**的 `$huahai_admin_route_allowed`：

```nginx
    "~^GET:/api/iot/admin/v1/billing/models$" 1;
    "~^PUT:/api/iot/admin/v1/billing/models/[A-Za-z0-9_.:-]{1,128}$" 1;
    "~^GET:/api/iot/admin/v1/billing/features$" 1;
    "~^PUT:/api/iot/admin/v1/billing/features/[A-Za-z0-9_.:-]{1,128}$" 1;
    "~^GET:/api/iot/admin/v1/billing/usage/summary$" 1;
    "~^GET:/api/iot/admin/v1/billing/usage/records$" 1;
```

两层各自 `nginx -t` 通过后再 reload。不登录直接访问应返回 401 或 403，**返回 404 说明漏了一层**：

```bash
curl -s -o /dev/null -w '%{http_code}\n' "https://<后台域名>/api/iot/admin/v1/billing/models"
```

收费服务本身（8096）不经 nginx、不对外。

### 20.12 核对

1. 在小程序做一次拍照识别 → 平台超级管理员打开电脑后台“AI 用量与成本”页，出现这一笔；成本和 `farm.model_usage_records` 里这次识别的 `cost_yuan` 一致：

   ```bash
   pgdb huahai_iot -Atc "SELECT source_id, attempt_no, model, cost_yuan FROM farm.model_usage_records ORDER BY created_at DESC LIMIT 1"
   ```

2. **故障演练**（用户同意后做）：`systemctl stop huahai-billing` → 再做一次识别 → 识别照常成功，`/var/lib/huahai-iot-admin/billing-spool/` 里多一个 `.json` 文件；
   `systemctl start huahai-billing`，**等 30 秒以上**（调用方连不上一次后熔断 30 秒，这期间的调用不尝试连接、照样落留存）→ 再做一次识别；
   补报在该进程这次成功连上收费服务时触发，之后留存文件消失、页面上出现这两笔、每笔只有一行。
3. 后台“模型成本”页的“未登记”列表里出现的模型，按 20.14 登记单价。
4. **再执行一次 111**（补齐切换期间新增的拍照识别记录；已经由服务记过的同一调用不会被覆盖）：

   ```bash
   pgdb huahai_iot < "$S/sql/baseline/next/111_billing_import_kb_history.sql"
   ```

   读输出：`NOTICE` 报新导入 / 已存在 / 跳过各多少行；**出现“跳过”WARNING 就停**，按 20.4 的“111 跳过行”人工核对列出的编号。

5. `systemctl status huahai-billing --no-pager`（内存、CPU）、`top` 一两分钟，其他单元没有被挤占；各调用方单元 `NRestarts` 不涨。

### 20.13 回退

- **立即回到不计量**（最常用）：把各进程环境文件里的 `HUAI_BILLING_URL`（8081 是 `HUAI_ADMIN_BILLING_URL` 和 `HUAI_ADMIN_BILLING_TOKEN_FILE` 两行一起）注释掉，逐个重启。之后没有任何进程连收费服务。
- **停收费服务**：`systemctl disable --now huahai-billing`。之后的发布只给它换 drop-in，不会把它拉起来。不先做上一步也不影响业务（调用方放行并落留存），只是留存目录会积累文件。
- **代码**：`python3 scripts/release/deploy.py rollback backend --name <短名> --date <发布日期> --yes`；回滚目标里没有收费代码时脚本对 `huahai-billing` 执行 `systemctl stop`。
- **数据库对象可以留着不动**（旧代码不碰 billing 区；112 只多返回两个键）。需要删时先回代码，再按 112、111、110 的顺序执行回退脚本：

  ```bash
  for f in 112_koi_score_claim_unit 111_billing_import_kb_history 110_billing_core; do
    pgdb huahai_iot < "$S/sql/baseline/next/rollback/${f}_down.sql" || break
  done
  ```

  112 回退把 `farm.koi_score_claim` 恢复成 048 原文；111 回退不删任何行（导入的行保留、标记 `imported`）；
  **110 回退在 `billing.usage_records` 或 `billing.authorizations` 有行时拒绝执行**，什么都不删——用量只追加，确实要删先导出备份、经用户另行批准再清表。
  `huahai_billing_login` 仍是 `huahai_billing_service` 的成员时角色保留，确定不用后再单独删登录账号。
- 令牌文件、`/etc/huahai-billing`、系统用户 `huahai-billing` 留着无害，确定不用后再删。

### 20.14 以后新增模型或换模型

- 新模型第一次被调用时会照样记账（成本为空），出现在后台“模型成本”页的“未登记”列表里；到该页登记单价（TOKEN 按输入 token 分档，或 CALL / IMAGE / SECOND 的单价）。
  **改价只影响以后的用量**，旧用量保留当时的单价和成本。换模型前先登记新模型单价，再改各进程的模型配置。
- 锦鲤评分按模型版本号记账（`model_code` = 模型包版本，例如 `koi-rank-20261205`）：17.13 换模型版本后，要给新版本号登记单价（`SECOND` 或 `CALL`）。
- 新增接入系统或新调用方：按 20.7 生成令牌、登记，接入写法见 `docs/plans/AI_BILLING_API_CONTRACT_20261208.md`。

## 21. AI 会员：开通与额度（收费系统第二期，迁移 113–116，未上线）

在第 20 章的计量之上加“开通与额度”：平台给塘和地块核定面积、按面积单元报价、建单和确认到账、赠送和试用；
每家公司每周有额度，按点数扣；总开关三档 `METER_ONLY`（只记账，上线默认）→ `OBSERVE`（观察）→ `ENFORCE`（真拦截）。
**上线时是 `METER_ONLY`：对外行为和第一期完全一样**，用户只会多看到一个“AI 会员”入口，显示“未开通”。
平台后台“AI 用量与成本”页多四栏（价格与参数、面积核定、公司会员、观察清单）；电脑后台公司侧多“AI 会员”页（概况给公司成员，办理只给公司最高权限）。
小程序的“AI 会员”页在小程序仓库，另有计划 `docs/plans/AI_BILLING_PHASE2_MINIAPP_PLAN_20261209.md`，单独发版。
设计 `docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md`，计划 `docs/plans/AI_BILLING_PHASE2_PLAN_20261209.md`，接入说明 `docs/plans/AI_BILLING_API_CONTRACT_20261208.md`（“第二期：开通与额度”一节）。

### 21.1 东西和位置

| 东西 | 位置 |
|---|---|
| 迁移 / 回退 | `sql/baseline/next/113_billing_entitlement_tables.sql`、`114_billing_membership.sql`、`115_billing_enforcement.sql`、`116_ai_report_unit_access.sql`；回退在 `sql/baseline/next/rollback/` 下同名 `_down.sql` |
| 收费服务 | 仍是第 20 章的 `huahai-billing`（8096），新增 `POST /v1/check`、`GET /v1/tenants/{公司}/quota` 和一组 `/v1/admin/*` 管理接口；**单元、环境文件、系统用户、数据库账号、令牌都不变** |
| 8081 | 平台路由 `src/huahai_iot_admin/billing_admin.py`（18 条，全部只给平台超管）；公司路由 `src/huahai_iot_farm/ai_membership_api.py`（6 条）；拍照识别和品相评分提交前的预查 `src/huahai_iot_farm/ai_gate.py`；公司版 AI 分析报告的查看条件 `src/huahai_iot_farm/ai_report_company_api.py`（只在 `OBSERVE` / `ENFORCE` 档用 116） |
| 后台进程 | 拍照识别、质量报告解读、锦鲤每日摘要、锦鲤品相评分、检测报告识别：被拒时按各自方式降级（见 21.9）；`METER_ONLY` 下不会被拒 |
| nginx | 管理后台 map 18 条（`deploy/nginx-admin-route-map.conf.example` 里紧跟第一期 6 条 `billing/` 之后）；农事第一张 map 6 条（`deploy/farm/nginx-farm-route-map.conf.example` 里紧跟公司版 `ai-reports` 那一条） |
| 环境变量 | **不新增**。8081 继续用第 20.9 第 2 步的两个 `HUAI_ADMIN_BILLING_*`（预查和公司页额度都经这个管理客户端，`check` / `quota` 两种令牌都收）；农事各进程继续用 `HUAI_BILLING_*` |

### 21.2 前提与确认点

- **第 20 章已上线**（110–112 已执行，`huahai-billing` 在跑，8081 和农事各进程已配好变量）。没上线就先做第 20 章。
- 本次属 **L2**（迁移、nginx、权限相关代码，见 `docs/operations/release-tiers.md`）。**本章每一步执行前都要用户当次明确同意**，一步的同意不延续到下一步；
  推送、合并 main 另行同意；**21.11 每换一档都要用户另行同意**。这些步骤只由运维在主机上执行，开发代理不连生产、不代为执行。
- 发布前核对线上 `RELEASE-SHA` 是 `origin/main` 的祖先（同 17.1）。
- 数据库命令用第 20 章开头定义的 `pgdb` / `pgdump` / `pgtoc`（物联网主机 root shell，以 `huahai_owner` 连接）。

**执行顺序：21.2 确认 → 21.3 备份 → 21.4 迁移 113、114、115、116 → 21.5 nginx → 21.6 发布平台代码和网页 → 21.7 核对 → （以后）21.11 三步换档。**
迁移必须在代码之前：新的收费服务启动时自检它要用的全部接口函数（`store.py` 的 `_CONTRACT`，含 113–115 新增的 20 个），缺一个就不启动
（`BILLING_CONTRACT_REQUIRED`；调用方按“连不上”放行，业务不受影响，但计量中断）。公司版 AI 报告只在总开关为 `OBSERVE` / `ENFORCE` 时调 116 的函数；`METER_ONLY`、收费服务没接或连不上时不调，和第一期一样只看手动开关——116 仍要先于代码执行，免得换档后才发现缺函数。
nginx 先加无害（旧代码对新路径返回 404），所以排在发布之前，发布脚本的 `check --nginx-done` 表示两层都已加好。

### 21.3 备份

同 20.3，文件名改成 `huahai_iot-before-113.dump`，**把备份文件完整路径记进部署记录**：

```bash
B=/data/backups/huahai-billing2-$(date +%Y%m%d)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-113.dump" \
  && pgtoc < "$B/huahai_iot-before-113.dump" > "$B/huahai_iot-before-113.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-113.toc") 行目录"
```

### 21.4 迁移：113 → 114 → 115 → 116（在平台代码之前）

- **113** 建第二期的表（参数、计费类别、优惠活动、计费对象与核定记录、公司会员、订单 / 明细 / 收款 / 退款、赠送、权益、每周账、本周追加），
  放宽 `billing.authorizations` 的两条 CHECK（`decision` 加 `DENY`、`mode` 加 `OBSERVE` / `ENFORCE`）并加 `would_deny`、`denied_objects` 两列，
  给 `billing.usage_records` 加 5 列（类别、倍率、点数、是否扣额度、所在周；只加列，只追加触发器不变）；参数、类别、优惠活动的管理函数。
  初始数据：8 个参数（`ENFORCEMENT_MODE` = `METER_ONLY`，`TRIAL` 关）、IOT 的 4 个类别（估算价，未定价）、3 个优惠活动（全部关着）。
  前置：110 已执行，否则拒绝（`113 被拒绝：billing 区不存在`）。
- **114** 只加函数（面积核定、报价、订单、赠送、试用、公司会员总览），另加 `billing.grant_batches` 表和 `billing.refunds.command_id` 列。前置：113 已执行，否则拒绝。
- **115** 只改函数：`authorize`、`record_usage` 换成第二期版本（`METER_ONLY` 下 `authorize` 的应答是第一期的三项加一个空的 `denied_objects`），
  新增 `check`、`tenant_quota`、`admin_watchlist`。前置：114 已执行，否则拒绝。
- **116** 加两个农事函数 `farm.company_ai_reports_for_units`、`farm.company_ai_report_asset_station_for_units`（只授 `huahai_farm_runtime`）和一个内部函数，
  096 的函数一字不改、不改表、不改数据：**只在总开关为 `OBSERVE` / `ENFORCE` 时**，平台手动开关关着、但报告涉及的塘和地块里至少有一个已开通 AI 会员，公司也能看这份公司版报告；
  `METER_ONLY`、收费服务没接或连不上时接口层不调这两个函数，和第一期一样只看手动开关（传入空或 NULL 也只看开关）。前置：096 已执行，否则拒绝。
- 四个都在单个事务里，`lock_timeout` 5 秒，可重复执行；113–115 只动 `billing` 区，不涉及历史投影函数指纹契约。

取文件（同 20.4，从发布提交打包，解开的目录记作 `$S`）：

```bash
# 本机仓库
git archive --format=tar <发布提交> sql/baseline/next > billing2-<日期>.tar
# 传到物联网主机后（root）
S=/data/import/billing2-<日期>; install -d -m 0700 "$S" && tar -xf billing2-<日期>.tar -C "$S"
```

**第一步：在备份恢复出的临时库上试跑**（同第 12 节），顺序固定，任何一个失败立即停止：

```bash
( for f in 113_billing_entitlement_tables 114_billing_membership 115_billing_enforcement 116_ai_report_unit_access; do
    pgdb huahai_iot_restore_test < "$S/sql/baseline/next/$f.sql" || exit 1
  done ) && echo 试跑全部通过
```

**没有打印“试跑全部通过”就停**，回报，不要往下执行生产。

**第二步：试跑通过、用户同意后在生产执行**（单独粘贴这一段）：

```bash
( for f in 113_billing_entitlement_tables 114_billing_membership 115_billing_enforcement 116_ai_report_unit_access; do
    pgdb huahai_iot < "$S/sql/baseline/next/$f.sql" || exit 1
  done ) && echo 生产执行完成
```

执行后核对（`pgdb huahai_iot -At <<'SQL'` … `SQL`），每一行后面是期望值：

```sql
-- 113
SELECT count(*) FROM billing.settings;                                                         -- 8
SELECT value #>> '{}' FROM billing.settings WHERE setting_key = 'ENFORCEMENT_MODE';             -- METER_ONLY
SELECT count(*) FROM billing.categories WHERE system_code = 'IOT';                              -- 4
SELECT count(*), count(*) FILTER (WHERE enabled) FROM billing.promotions WHERE system_code = 'IOT';   -- 3 | 0
SELECT has_function_privilege('huahai_billing_service', 'billing.admin_settings(text)', 'EXECUTE'),  -- t
       has_table_privilege('huahai_billing_service', 'billing.orders', 'SELECT');                    -- f
-- 114
SELECT to_regclass('billing.grant_batches') IS NOT NULL;                                        -- t
SELECT has_function_privilege('huahai_billing_service', 'billing.admin_order_confirm(text,text,jsonb)', 'EXECUTE');  -- t
SELECT (SELECT count(*) FROM billing.orders), (SELECT count(*) FROM billing.entitlements);       -- 0 | 0
-- 115
SELECT has_function_privilege('huahai_billing_service', 'billing.check(text,jsonb)', 'EXECUTE'),          -- t
       has_function_privilege('huahai_billing_service', 'billing.tenant_quota(text,text)', 'EXECUTE'),    -- t
       has_function_privilege('huahai_billing_service', 'billing.admin_watchlist(text,jsonb)', 'EXECUTE'),-- t
       has_function_privilege('huahai_billing_service', 'billing._decide(text,text,text,text[],timestamptz)', 'EXECUTE');  -- f
-- 116
SELECT has_function_privilege('huahai_farm_runtime', 'farm.company_ai_reports_for_units(uuid[])', 'EXECUTE'),                      -- t
       has_function_privilege('huahai_farm_runtime', 'farm.company_ai_report_asset_station_for_units(uuid,uuid[])', 'EXECUTE'),   -- t
       has_function_privilege('huahai_farm_runtime', 'farm.company_ai_report_picked_any()', 'EXECUTE');                           -- f
SELECT farm._history_contract_ok();                                                             -- t（执行前后不变）
```

### 21.5 nginx 两层各加 24 条路由

照 20.11 的做法，两层（边缘与 IoT）**各加一次**，加完各自 `nginx -t` 通过后再 reload：

1. **管理后台 map `$huahai_admin_route_allowed`**：`deploy/nginx-admin-route-map.conf.example` 里注释“AI 收费第二期（开通与额度）”下面的 18 条，紧跟第一期 6 条 `billing/` 之后。
   公司编号、订单编号是 UUID 正则；参数键、类别代码、优惠代码用 `[A-Z][A-Z0-9_]{1,39}`，对象编号用 `[A-Za-z0-9_-]{1,64}`（与接口的校验相同）：

   ```nginx
       "~^GET:/api/iot/admin/v1/billing/settings$" 1;
       "~^PUT:/api/iot/admin/v1/billing/settings/[A-Z][A-Z0-9_]{1,39}$" 1;
       "~^GET:/api/iot/admin/v1/billing/categories$" 1;
       "~^PUT:/api/iot/admin/v1/billing/categories/[A-Z][A-Z0-9_]{1,39}$" 1;
       "~^GET:/api/iot/admin/v1/billing/promotions$" 1;
       "~^PUT:/api/iot/admin/v1/billing/promotions/[A-Z][A-Z0-9_]{1,39}$" 1;
       "~^GET:/api/iot/admin/v1/billing/tenants$" 1;
       "~^GET:/api/iot/admin/v1/billing/tenants/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$" 1;
       "~^GET:/api/iot/admin/v1/billing/tenants/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/objects$" 1;
       "~^PUT:/api/iot/admin/v1/billing/tenants/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/objects/[A-Za-z0-9_-]{1,64}$" 1;
       "~^POST:/api/iot/admin/v1/billing/tenants/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/quote$" 1;
       "~^POST:/api/iot/admin/v1/billing/tenants/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/orders$" 1;
       "~^GET:/api/iot/admin/v1/billing/orders$" 1;
       "~^POST:/api/iot/admin/v1/billing/orders/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/confirm$" 1;
       "~^POST:/api/iot/admin/v1/billing/orders/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/cancel$" 1;
       "~^POST:/api/iot/admin/v1/billing/orders/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/refund$" 1;
       "~^POST:/api/iot/admin/v1/billing/grants$" 1;
       "~^GET:/api/iot/admin/v1/billing/watchlist$" 1;
   ```

2. **农事第一张 map `$huahai_farm_route_allowed`**（不是 `$huahai_farm_admin_route_allowed`，放错仍是 404）：`deploy/farm/nginx-farm-route-map.conf.example` 里注释“AI 收费第二期”下面的 6 条：

   ```nginx
       "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/ai-membership$" 1;
       "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/ai-membership/objects$" 1;
       "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/ai-membership/quote$" 1;
       "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/ai-membership/orders$" 1;
       "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/ai-membership/orders$" 1;
       "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/ai-membership/orders/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/cancel$" 1;
   ```

不登录直接访问应返回 401 或 403，**返回 404 说明漏了一层或放错 map**（`<公司编号>` 换成任意一个 UUID 形状的值即可）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' "https://<后台域名>/api/iot/admin/v1/billing/settings"
curl -s -o /dev/null -w '%{http_code}\n' "https://<农事域名>/api/iot/farm/v1/organizations/<公司编号>/ai-membership"
```

### 21.6 发布平台代码和网页

按 `docs/operations/deploy-script.md` 发后端和网页（同 20.10）：

```bash
python3 scripts/release/deploy.py check --migrations-applied --nginx-done --deploy-reviewed --l2-approved
python3 scripts/release/deploy.py backend --name ai-membership          # dry-run，看清改动
python3 scripts/release/deploy.py backend --name ai-membership --yes
```

`huahai-billing` 是可选单元，发布脚本切 release 后对它 `try-restart`；摘要里那一行应是 active。不是 active 就看
`journalctl -u huahai-billing -n 30 --no-pager`：出现 `BILLING_CONTRACT_REQUIRED` 说明 21.4 没执行完（或执行在了别的库），先补迁移再 `systemctl restart huahai-billing`。
发布后照 20.2 看 `systemctl status huahai-billing --no-pager` 的 Memory / CPU。网页（admin-web）照常发布。

### 21.7 核对（上线当天，`METER_ONLY`）

1. **对外行为和第一期一样**：在小程序做一次拍照识别 → 照常出结果；看这次放行记录是放行、只记账、没有“会被拦”：

   ```bash
   pgdb huahai_iot -Atc "SELECT feature_code, decision, mode, would_deny, denied_objects FROM billing.authorizations ORDER BY created_at DESC LIMIT 1"
   # 期望：KB_RECOGNITION|ALLOW|METER_ONLY||{}
   ```

   后台“AI 用量与成本”页照常出现这一笔（同 20.12 第 1 步）。
2. **平台页四栏能打开**：平台超级管理员打开“AI 用量与成本”，“价格与参数”（显示 8 个参数，总开关是“只记账”，4 个类别、3 个优惠活动）、
   “面积核定”（选一家公司能列出它的塘和地块，都是“未核定”）、“公司会员”、“观察清单”四栏都能打开，没有报错提示。
3. **公司页显示“未开通”**：用一个公司最高权限账号打开电脑后台“AI 会员”页（或小程序“AI 会员”入口，如果小程序已发版），状态是“未开通”，没有百分比；
   普通成员只看到概况、看不到办理入口。
4. `journalctl -u huahai-iot-admin -n 50 --no-pager` 和 `journalctl -u huahai-billing -n 50 --no-pager` 没有 Traceback；
   `systemctl status huahai-billing --no-pager` 内存、CPU 和上线前相当。

### 21.8 回退

- **立即回到第一期行为（最常用）**：总开关换回 `METER_ONLY`（平台后台“价格与参数”栏，填原因）。之后不再拦截，也不再记“会被拦”；
  公司版 AI 报告也回到只看手动开关（手动开关关着、只因有已开通塘或地块才能看的公司，换回后就看不到了）。
  已扣的额度、已建的订单和权益都留着（用量在任何一档都照扣，有有效权益的公司换回后百分比仍会变）。页面打不开时的应急办法：`systemctl stop huahai-billing`——所有调用方按“连不上”放行、用量落本地留存，
  恢复后补报（同 20.13）。
- **代码**：`python3 scripts/release/deploy.py rollback backend --name <短名> --date <发布日期> --yes`。回到第一期代码时数据库对象可以留着
  （第一期代码不调第二期的函数；第一期客户端不看 `authorize` 的结果，`METER_ONLY` 下的应答形状也兼容）。nginx 多出的 24 条留着无害（旧代码返回 404）。
- **数据库**：需要删时**先回代码**，再按 **116 → 115 → 114 → 113** 的顺序执行回退脚本，任何一个拒绝就停：

  ```bash
  for f in 116_ai_report_unit_access 115_billing_enforcement 114_billing_membership 113_billing_entitlement_tables; do
    pgdb huahai_iot < "$S/sql/baseline/next/rollback/${f}_down.sql" || break
  done
  ```

  各自拒绝执行的条件（拒绝时什么都不改）：

  | 回退 | 做什么 | 拒绝执行的条件 |
  |---|---|---|
  | 116 | 删 116 的三个农事函数，不动 096、不删数据 | 有 116 以外的函数引用这三个函数（更晚的迁移），要先回退那些迁移。另外：096 的回退要等 116 回退后才放行 |
  | 115 | `authorize`、`record_usage` 恢复成 110 原文，删 `check` / `tenant_quota` / `admin_watchlist` 等；不改表、不删数据 | 执行角色既不是超级用户、也没有 BYPASSRLS（用 `huahai_owner`） |
  | 114 | 删 114 的函数、`billing.grant_batches` 表和 `billing.refunds.command_id`；不删 113 的表和数据 | 同上（执行角色）；**115 还在**（`billing.tenant_quota(text, text)` 存在），要先回退 115 |
  | 113 | 删第二期的表、函数和列，`authorizations` 两条 CHECK 恢复成 110 的写法 | 执行角色不对；**114 还在**（`billing._ledger(text, text, date)` 或 `billing.grant_batches` 存在），要先回退 114；**`billing.orders`、`billing.entitlements`、`billing.grants`、`billing.objects` 任一有行**（订单、权益、赠送、核定过的面积会一并删掉——21.11 第一步核定过面积后就一定拒绝）；**`billing.authorizations` 里有 `DENY` 或非 `METER_ONLY` 档位的行**（换过“观察”或“真拦截”后就会有） |

  113 拒绝时：确实不要这些数据，先导出备份、经用户另行批准清表，再重新回退；`change_log` 只追加，里面已有第二期记录时 113 回退保留第二期的 entity CHECK、只打 NOTICE。
  回退 115 之后收费服务必须已是第一期代码（新代码启动自检会因缺函数拒绝启动）。

### 21.9 被拒时各处的表现（`ENFORCE` 档才会出现）

| 功能 | 在哪里拦 | 被拒时 |
|---|---|---|
| 拍照识别 | 8081 提交时预查（`check`）；后台进程调模型前 `authorize` | 提交回 **HTTP 402**（`AI_NOT_ENTITLED` / `AI_EXPIRED` / `AI_QUOTA_EXHAUSTED`），不建任务；进程里被拒的任务以 `KB_RECOGNITION_AI_NOT_ENTITLED` / `_EXPIRED` / `_QUOTA_EXHAUSTED` 结束（库里拍照识别的错误码只收 `KB_RECOGNITION_` 开头的），不换后备模型、不算失败 |
| 锦鲤品相评分 | 8081 提交时预查；评分进程 `begin` 时看结果 | 提交回 402；进程里被拒的评分以对应原因结束 |
| 养殖质量报告 AI 解读 | 解读前 `authorize` | 报告照常生成，只有程序分析，解读位置写明原因 |
| 锦鲤每日摘要 | 生成前 `authorize` | 用规则文字 |
| 检测报告识别 | 识别前 `authorize` | 记下原因，按现有降级处理 |
| AI 分析报告（承保基地）、塘图识别、说明书识别 | 平台出钱，永不拦 | — |

收费服务连不上、超时、出错时以上全部放行（第一期约定不变）。

### 21.10 以后改参数

价格、类别、优惠活动、试用、加量包等都在平台后台“价格与参数”栏改，每次改都记操作人和原因（`billing.change_log`）。
改类别时可选“立即生效”（同时改这一类此刻有效权益的每周额度和倍率；月价不改）或只对之后新建的权益生效。**改价前先和用户确认数值。**

### 21.11 上线后的三步（每换一档都要用户当次同意）

1. **填参数并核定**（仍是 `METER_ONLY`）：用户定下各类别的单元大小、月价、倍率后，在“价格与参数”栏填好；在“面积核定”栏逐家核定现有的塘和地块（类别 + 核定面积）。
   这一步之后 113 的回退会拒绝（见 21.8），这是预期的。
2. **换“观察”（`OBSERVE`）**：用户同意后在“价格与参数”栏把总开关换成“观察”，填原因。仍然全部放行，但每次调用都记“如果真拦截会不会被拦”；
   额度在任何一档都照扣（`record_usage` 不看档位，`METER_ONLY` 下有权益的公司也扣，只是上线时还没有权益），所以第一步之后有权益的公司就有百分比；
   **换到这一档的同时，公司版 AI 报告开始按已开通对象放行**：有已开通塘或地块的公司，手动开关关着也能看涉及这些塘或地块的公司版报告。跑一到两周，看“观察清单”里会被拦到谁、次数多少，以及没开通的公司“如果全部开通上周会用掉百分之几”是否合理。
3. **换“真拦截”（`ENFORCE`）**：用户定好价格、过渡期和开始日期，平台先给老公司赠送过渡期（“公司会员”栏的赠送），用户同意后把总开关换成“真拦截”，填原因
   （页面先列出过去 7 天会被拦的公司和次数，确认后才生效）。“第一次用完自动送”只在这一档才发生。换档后当天抽查一次拍照识别（有权益的照常、没开通的被拒并有提示），
   再看 `journalctl -u huahai-billing` 没有异常。

每一步都能退回上一档；退回 `METER_ONLY` 等于回到第一期的行为（见 21.8 第一条）。

## 22. 新盒子 ED2 和两路 485（迁移 130、131，2026-12-15 已上线）

让“加盒子”向导能装 HaaS506-ED2（走 WiFi、两路 485），ED1 的行为不变。本章只写上线要做的事；原因、实物验收和通过标准见计划
`docs/plans/ED2_GATEWAY_DUAL_RS485_PLAN_20261214.md`（Task 9），设计见 `docs/plans/ED2_GATEWAY_DUAL_RS485_DESIGN_20261208.md`。
属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 20 章开头定义的 `pgdb` / `pgdump` / `pgtoc`。

**顺序：22.1 迁移 130、131 → 22.2 后端 → 22.3 手工切三个服务 → 网页（`deploy.py web`）→ 确认 ED1 正常 → 22.4 登记 ED2 程序包。**

### 22.1 迁移（在代码之前）

| 迁移 | 做什么 | 锁 |
|---|---|---|
| 130 `130_gateway_hardware_models.sql` | 建型号表和核对记录表；改装机、登记安装包等 5 个函数；安装包的两条固定值约束换成外键 | `iot.gateway_install_bundles` 短暂独占 |
| 131 `131_gateway_multi_bus.sql` | 加总线清单函数和存配置时的核对；改配置快照、首次接入、登记程序等 6 个函数 | `iot.sensor_configuration_versions` 短暂不能写，读不受影响 |

- 先确认没有进行到一半的装机，结果应为 0：

  ```sql
  SELECT count(*) FROM iot.gateway_onboardings WHERE phase NOT IN ('READY', 'CANCELLED', 'EXPIRED');
  ```

- 备份，并先在恢复出的临时库上试跑（做法同 21.3、21.4），再在生产**先 130、后 131**：

  ```bash
  ( for f in 130_gateway_hardware_models 131_gateway_multi_bus; do
      pgdb huahai_iot < "$S/sql/baseline/next/$f.sql" || exit 1
    done ) && echo 生产执行完成
  ```

- 两个都在单个事务里，等锁最多 5 秒，可重复执行，不改已有数据。函数体和核对过的不一致会报“被拒绝”并整个撤销，这时停下查原因，不要改脚本硬跑。
- 核对：

  ```sql
  SELECT hardware, vendor_firmware, status FROM iot.gateway_hardware_profiles ORDER BY 1;   -- ED1-V2|2.1.6|ACTIVE、ED2-V1|0.1.1|ACTIVE
  SELECT DISTINCT iot.gateway_bus_ids(gateway_id) FROM iot.gateways;                        -- 每一行都只有一路，名字是 rs485-1 或 rs485
  ```

### 22.2 后端

照常 `deploy.py backend`（见 `docs/operations/deploy-script.md`）。它**不切**下面三个服务。

### 22.3 手工切三个服务

| 服务 | 为什么必须切 |
|---|---|
| `huahai-gateway-onboarding` | 旧代码给每台盒子都按 ED1 填配置，也只认一份配置模板 |
| `huahai-config-dispatch` | 盒子上线时由它登记型号；旧代码会把 ED2 记成 ED1-V2 / 2.1.6，其中 `iot.sensor_app_gateway_baselines` 那一行改不回来 |
| `huahai-config-download` | 旧代码的程序包上限是 131072 字节，ED2 的包超过它，下载不了 |

1. 先列出每个服务现用版本到新版本之间它会用到的文件差异，确认没有带上没打算上线的改动。
2. 放新模板：把仓库的 `firmware/ed1_v2/config.v2.example.py` 单独传到 `/opt/huahai-iot-platform/firmware/ed1_v2/`（release 里没有 `firmware/`）。
   **同目录的 `config.example.py` 永远不能覆盖**：已登记的 ED1 安装包只认线上那一份，它和仓库里的同名文件内容不同。传之前、之后各核对一次：

   ```bash
   cd /opt/huahai-iot-platform/firmware/ed1_v2 && sha256sum config.example.py config.v2.example.py
   # config.example.py 以 cda07c70dfa2 开头；config.v2.example.py 以 0f1764756486 开头
   ```

   换新服务器时，`config.example.py` 要从旧服务器拷，不能用仓库那份。
3. 逐个切，一个确认正常再切下一个。每个服务加一份新的 drop-in，旧的留作备份：`WorkingDirectory` 和 `PYTHONPATH` 指向新 release（从 `EnvironmentFile` 里取 `PYTHONPATH` 的，改那个文件）。
   装机服务还要改 `ExecStart`（先写一行空的 `ExecStart=`）：
   - 脚本路径也换成新 release 的 `scripts/run_gateway_onboarding_service.py`。**只改 `PYTHONPATH` 会起不来**：旧脚本和新代码的参数对不上。
   - 保留原来的 `--config-template`，再加一个 `--config-template /opt/huahai-iot-platform/firmware/ed1_v2/config.v2.example.py`。
4. 看装机服务日志：应有两行 `CONFIG_TEMPLATE_LOADED`（指纹同上），不能有 `CONFIG_TEMPLATE_MISSING`。出现 `CONFIG_TEMPLATE_CHECK_SKIPPED` 说明没查成数据库，要先查清。

**两条不能违反的顺序：**

1. `huahai-gateway-onboarding` 和 `huahai-config-dispatch` **都**换成新代码之前，不登记 ED2 安装包。
2. 这两个服务任何一个要退回旧代码之前，先确认没有 ED2 停在“安装中 / 等待上线”，结果应为 0：

   ```sql
   SELECT count(*) FROM iot.gateway_onboardings WHERE probe->>'hardware' = 'ED2-V1' AND phase IN ('INSTALLING', 'WAITING_DEVICE');
   ```

### 22.4 登记 ED2 程序包

命令见 `deploy/sensor-config/README.md`“按型号打包和登记”。**登记安装包之后，数据库就退不回去了（见 22.5），所以放在最后，先确认 ED1 一切正常。**

登记前，这一版程序必须先在一台真的 ED2 上跑过（检查项见 `docs/plans/ED2_GATEWAY_DUAL_RS485_PLAN_20261214.md` Task 9 Step 5b）。模拟盒子和自动测试通过不能代替这一步。

### 22.5 回退

顺序和上线相反：先退代码（网页、后端、三个服务；先过上面第 2 条），再回退 131，最后 130。脚本在 `sql/baseline/next/rollback/`：

```bash
( for f in 131_gateway_multi_bus 130_gateway_hardware_models; do
    pgdb huahai_iot < "$S/sql/baseline/next/rollback/${f}_down.sql" || exit 1
  done ) && echo 回退执行完成
```

| 回退 | 拒绝执行的条件（什么都不改） |
|---|---|
| 131 | 有任何一版配置带两路以上 485 |
| 130 | 131 还在；或已有 ED2 的安装包、检测过 ED2 的装机记录（取消了的也算）、ED2 的能力行 |

所以**从登记 ED2 安装包或检测第一台 ED2 起，130 退不回去；从存下第一份两路配置起，131 也退不回去**。之后数据库不回退，只能往前修；代码仍可以单独退，但 ED2 的装机和加探头在修好之前不能用。

## 23. 设备中心分清盒子“还没装好”和“已上线，待加探头”（迁移 132，2026-12-15 已上线）

**顺序：备份 → 迁移 132 → 后端 → 网页。** 新后端启动时要求 `farm.device_gateway_link(uuid[])`，缺了启动即报错，所以迁移必须在前。发布脚本要带 `--migrations-applied`。

132 只加一个只读函数，并给它的属主 `huahai_farm_iot_read_owner` 授 `iot.gateway_onboardings`、`iot.sensor_control_state` 共 5 列的只读（列授权 + 只读策略），不改已有数据。建策略要短暂锁这两张表，5 秒拿不到锁就中止、什么都不改，重跑即可。

回退：先把后端切回上一版，再执行 `sql/baseline/next/rollback/132_device_gateway_link_down.sql`；不丢数据，任何时候都能退。网页不用跟着退：旧后端不给新字段时按原来的样子显示。

## 24. 基地与设备重做 第 1 步“打通地方”（迁移 133，2026-12-16 已上线）

公司负责人能新建自己公司的基地；顶栏选公司；基地列表和基地页。属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 20 章开头定义的 `pgdb` / `pgdump` / `pgtoc`。
计划见 `docs/plans/DEVICE_MANAGEMENT_STEP1_PLACES_PLAN_20261216.md`，验收记录见 `docs/plans/DEVICE_MANAGEMENT_STEP1_ACCEPTANCE_20261216.md`。

**顺序：备份 → 迁移 133 → 后端 → nginx 两层各加 2 条路由 → 网页。** 先发网页会读不到基地。发布脚本要带 `--migrations-applied`。

### 24.1 迁移 133

`sql/baseline/next/133_company_owner_create_station.sql` 只换 `admin_rpc.create_station` 三个函数（11、12、13 个参数）开头的权限判断，不改表和数据，在单个事务里，可重复执行。

它会整段覆盖函数，所以执行前先核对线上现在的函数就是写迁移时看到的那一版：

```sql
SELECT pronargs, md5(prosrc) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
 WHERE nspname = 'admin_rpc' AND proname = 'create_station' ORDER BY 1;
```

| 参数 | 执行前 | 执行后 |
|---|---|---|
| 11 | `5200434abb56b00f2120b6eebe9e85d0` | `8f39ad8ac5b8af283eb07276972a2b6e` |
| 12 | `a79c62214a4670c1e2d4d6750286d312` | `63639d179a63914182292cb5b8fdee3e` |
| 13 | `ec71331ebd5150918b3e749af5e1200b` | `2fa743732f984e0db8c1645982a3cf16` |

**执行前有任何一个对不上就停下**：说明线上改过这个函数，直接执行会把那次改动盖掉。先查清差别，再重写迁移。

### 24.2 nginx 两层各加 2 条路由

照 15.2 的做法：`deploy/farm/nginx-farm-route-map.conf.example` 里“基地列表、基地详情”下面两条 GET，照原样加进**边缘与 IoT 两台**的 `$huahai_farm_route_allowed`。两层各自 `nginx -t` 通过后再 reload。

不登录直接访问，两条都应返回 401，**返回 404 说明漏了一层**：

```bash
curl -s -o /dev/null -w '%{http_code}\n' "https://<后台域名>/api/iot/farm/v1/organizations/00000000-0000-4000-8000-000000000000/bases"
curl -s -o /dev/null -w '%{http_code}\n' "https://<后台域名>/api/iot/farm/v1/organizations/00000000-0000-4000-8000-000000000000/bases/00000000-0000-4000-8000-000000000000"
```

### 24.3 上线前要先查的（只读）

数据库的报错要是英文：`SHOW lc_messages;` 应为 `en_US.utf8`、`C` 这类。不是英文时，只管部分基地的人新建基地只会看到笼统的报错，看不到“你只管部分基地，不能新建基地”。

新的基地页按公司成员身份打开。只有后台授权、不是公司成员的账号进不去，要先列出有没有这样的在用账号，有就先把人加进公司，再发网页。平台超级管理员不受影响，大屏幕账号本来就不进后台，都不列。

```sql
SELECT a.user_id AS account_id, s.organization_id AS company_id, string_agg(DISTINCT s.kind, ',') AS scope_kind
  FROM iam.admin_users a
  JOIN (SELECT user_id, organization_id, 'COMPANY' AS kind FROM iam.user_organization_scopes
         WHERE valid_from <= now() AND (valid_until IS NULL OR valid_until > now())
        UNION ALL
        SELECT x.user_id, t.organization_id, 'STATION' FROM iam.user_station_scopes x JOIN iot.stations t USING (station_id)
         WHERE x.valid_from <= now() AND (x.valid_until IS NULL OR x.valid_until > now())) s USING (user_id)
 WHERE a.status = 'ACTIVE'
   AND NOT EXISTS (SELECT 1 FROM iam.user_roles ur JOIN iam.roles r USING (role_id)
                    WHERE ur.user_id = a.user_id AND r.role_code = 'PLATFORM_SUPER_ADMIN' AND r.status = 'ACTIVE'
                      AND ur.valid_from <= now() AND (ur.valid_until IS NULL OR ur.valid_until > now()))
   AND NOT EXISTS (SELECT 1 FROM iam.screen_accounts d WHERE d.admin_user_id = a.user_id)
   AND NOT EXISTS (SELECT 1 FROM farm.business_users b JOIN farm.company_memberships m ON m.user_id = b.user_id
                    WHERE b.linked_admin_user_id = a.user_id AND b.status = 'ACTIVE'
                      AND m.organization_id = s.organization_id AND m.status = 'ACTIVE')
 GROUP BY 1, 2 ORDER BY 2, 1;
```

`scope_kind`：`COMPANY` 是授权到公司，`STATION` 是授权到基地。没有结果才能直接往下走。

### 24.4 回退

`scripts/release/deploy.py rollback` 退网页和后端；再执行 `sql/baseline/next/rollback/133_company_owner_create_station_down.sql`。只换回三个函数，不动数据：新建的基地、塘、地块和“默认分组”都照常能用。nginx 多出的两条 GET 可以留着。

## 25. 果园摄像头收图（第 1 期，迁移 120–122，2026-12-17 已上线）

盒子把照片传到一个只听本机的收图服务（单元 `huahai-camera-intake`，端口 **8097**），照片存数据盘；例行任务 `camera-routine` 按拍照计划生成轮次；电脑后台在基地页看照片。
设计 `docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md`，计划 `docs/plans/ORCHARD_CAMERA_PHASE1_PLAN_20261210.md`。

**属 L2：每一步执行前都要用户当次同意，只由运维在主机上执行。** 数据库命令用第 20 章开头定义的 `pgdb` / `pgdump` / `pgtoc`。

上线前先核对三件事，有一件不对就停：

```bash
systemctl --version | head -1      # ≥ 236，25.4 的 systemd-run --pipe 要用
pgdb huahai_iot -Atc "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname='huahai_owner'"      # t：收图函数以它的身份执行，要能绕过行级安全
pgdb huahai_iot -Atc "SELECT bool_and(has_table_privilege('huahai_owner', t, 'SELECT')) FROM unnest(ARRAY['iot.gateways','iot.stations','iot.organizations']) t"      # t
```

第三件在 25.7：`huahai-iot-admin` 能读收图账号写的照片文件。

**顺序：25.1 账号 → 25.2 目录 → 25.3 备份和迁移 → 25.4 数据库登录 → 25.5 上传专用钥匙 → 25.6 放行农事路由、发布代码、装两个单元 → 25.7 农事接口读照片 → 25.8 两层 nginx 的设备入口 → 25.9 核对。**

| 东西 | 值 |
|---|---|
| 系统账号和组 | `huahai-camera-intake`（`huahai-iot-admin` 加入这个组，只为读照片） |
| 照片目录 | `/data/huahai-camera/photos`，属主收图账号，目录 0750、文件 0640 |
| 上传专用钥匙目录 | `/var/lib/huahai-camera-intake/keys`，属主收图账号，目录 0700、文件 0600 |
| 配置目录 | `/etc/huahai-camera-intake`（0700）：`camera-intake.env`、`postgres.password` |
| 数据库 | 角色 `huahai_camera_intake`（迁移 121 建，不能登录），登录账号 `huahai_camera_intake_login` |
| 示例 | `deploy/farm/` 下 `huahai-camera-intake.service.example`、`camera-intake.env.example`、`huahai-farm-camera-routine.service.example`、`farm-camera-routine.env.example` |

25.1–25.5 时线上还是旧 release，要用的文件都取自发布提交（同 20.4），解开的目录记作 `$S`：

```bash
# 本机仓库
git archive --format=tar <发布提交> sql/baseline/next scripts deploy/farm src > camera-<日期>.tar
# 传到物联网主机后（root）
S=/data/import/camera-<日期>; install -d -m 0700 "$S" && tar -xf camera-<日期>.tar -C "$S"
VPY=/opt/huahai-iot-platform/.venv/bin/python   # 和线上平台环境不同时，换成 huahai-iot-admin 单元 ExecStart 里那个环境的 python
```

### 25.1 系统账号和组

```bash
useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /sbin/nologin huahai-camera-intake
ss -ltnp | grep ':8097 '      # 应无输出
```

### 25.2 目录

```bash
findmnt /data                 # 必须有输出：照片只放数据盘
O="-o huahai-camera-intake -g huahai-camera-intake"
install -d $O -m 0750 /data/huahai-camera /data/huahai-camera/photos
install -d $O -m 0700 /var/lib/huahai-camera-intake /var/lib/huahai-camera-intake/keys /etc/huahai-camera-intake
runuser -u huahai-camera-intake -- test -w /data/huahai-camera/photos && echo 可写
```

钥匙目录的属主必须是收图账号，否则 25.5 的脚本报 `CAMERA_DIRECTORY_OWNER_INVALID`，收图服务也不肯启动。

### 25.3 备份和迁移：120 → 121 → 122（在代码之前）

| 迁移 | 做什么 |
|---|---|
| 120 `120_orchard_camera_registry.sql` | 相机、视角、样本树、拍照计划四张表；文件用途加三种 |
| 121 `121_orchard_camera_intake.sql` | 轮次、上传、照片等表，收图函数，角色 `huahai_camera_intake` |
| 122 `122_camera_routine_scope.sql` | 例行任务的公司范围加 `camera-routine` |

**编号小，但在后面执行**：生产上已经先执行过（或会先执行）130–132，以及可能的 133。这是预留编号的结果，不用为编号顺序去回退它们；三个迁移不依赖、也不改 130–133。
22.5 的限制照旧：登记 ED2 安装包或检测第一台 ED2 之后，数据库退不回 130 以前。120–122 的执行和回退都不影响这一条，也不能绕过它。

1. 整库备份，**把完整路径记进部署记录**：

   ```bash
   B=/data/backups/huahai-camera-$(date +%Y%m%d)
   install -d -m 0700 "$B" \
     && pgdump > "$B/huahai_iot-before-120.dump" \
     && pgtoc < "$B/huahai_iot-before-120.dump" > "$B/huahai_iot-before-120.toc" \
     && echo "备份可读：$(wc -l < "$B/huahai_iot-before-120.toc") 行目录"
   ```

2. 记下历史契约。第一列必须是 `t`，否则停：

   ```bash
   pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"
   ```

3. 先在备份恢复出的临时库 `huahai_iot_restore_test` 上试跑（同第 12 节），通过并经用户同意后，把库名换成 `huahai_iot` 在生产执行：

   ```bash
   ( for f in 120_orchard_camera_registry 121_orchard_camera_intake 122_camera_routine_scope; do
       pgdb huahai_iot_restore_test < "$S/sql/baseline/next/$f.sql" || exit 1
     done ) && echo 执行完成
   ```

   没有打印“执行完成”就停，查原因，不要往下做。
4. 再查一次历史契约，两列必须和第 2 步完全相同。
5. `SELECT rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = 'huahai_camera_intake';` 应为 `f | f`。

### 25.4 数据库登录

```bash
( umask 077; openssl rand -hex 32 | tr -d '\n' > /etc/huahai-camera-intake/postgres.password )
cd "$S" && PYTHONPATH="$S/src" "$VPY" scripts/provision_sensor_database_login.py --service camera-intake \
  --dsn 'host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_owner' --password-file <huahai_owner 口令文件> \
  --expected-database huahai_iot --service-password-file /etc/huahai-camera-intake/postgres.password
# 应输出 READY_NOT_APPLIED；用户同意后，同一条命令末尾加 --apply 再跑一次，应输出 CONFIGURED_NOT_STARTED
install -m 0600 $O "$S/deploy/farm/camera-intake.env.example" /etc/huahai-camera-intake/camera-intake.env
chown huahai-camera-intake:huahai-camera-intake /etc/huahai-camera-intake/postgres.password
stat -c '%a %U %n' /etc/huahai-camera-intake/*      # 都是 600 huahai-camera-intake
```

不要 `cat` 口令文件，不要把口令贴进聊天、工单、提交。

以收图账号的身份、用刚装好的环境文件和口令文件连一次库（环境文件交给 systemd 读，口令不出现在命令行里）：

```bash
systemd-run --wait --pipe --quiet -p User=huahai-camera-intake -p Group=huahai-camera-intake \
  -p EnvironmentFile=/etc/huahai-camera-intake/camera-intake.env "$VPY" -I -c '
import os, psycopg
password = open(os.environ["HUAI_CAMERA_INTAKE_POSTGRES_PASSWORD_FILE"]).read().strip()
with psycopg.connect(os.environ["HUAI_CAMERA_INTAKE_POSTGRES_DSN"], password=password) as c:
    print(c.execute("SELECT 1").fetchone()[0])'      # 应输出 1
```

连不上就停，不要往下做。以后收图服务返回 503 `UNAVAILABLE` 时，先看它的日志和 `df -h /data`（磁盘不足、收图超时也回这个码）。这里连不上，或日志显示数据库连不上，再查：口令文件的属主与权限、本节的建账号命令是否加过 `--apply`、PostgreSQL 的 `pg_hba.conf` 是否放行 `huahai_camera_intake_login`。

### 25.5 给每台装相机的盒子装上传专用钥匙（root）

`<盒子编号>` 是 `iot.gateways.node_id`，不是 `gateway_code`（两者可以不同）；钥匙文件名就是 `<node_id>.key`。查法：

```bash
pgdb huahai_iot -c "SELECT display_name, node_id, gateway_code, auth_status FROM iot.gateways ORDER BY display_name"
```

由设备钥匙派生，收图服务只拿得到派生后的这一把。**必须用生产的完整 Python 环境（`$VPY`）运行，不能用系统自带的 `python3`**：脚本会连带导入平台代码，缺依赖就起不来。

```bash
cd "$S" && PYTHONPATH="$S/src" "$VPY" scripts/camera_upload_key.py \
  --control-dir /var/lib/huahai-sensor-config/control/keys --camera-dir /var/lib/huahai-camera-intake/keys \
  --owner huahai-camera-intake <盒子编号>
stat -c '%a %U:%G %n' /var/lib/huahai-camera-intake/keys/*.key   # 600 huahai-camera-intake:huahai-camera-intake
```

- 成功只打印文件路径；重复执行无害。**装完第一台就核对上面的属主和 0600**（以 root 改属主这一步没有在本机跑过），不对就停，不要继续装别的盒子。
- `UPLOAD_KEY_CONFLICT`：已有内容不同的钥匙，脚本不覆盖。先查清设备钥匙是不是换过，再决定。
- 以后每加一台装相机的盒子，都要做一次这一步，不用重启收图服务。

### 25.6 放行农事路由，发布代码，装两个单元

**先放行电脑后台要用的 8 条农事路由，再发代码。** 按 `deploy/farm/nginx-farm-route-map.conf.example` 里带 `camera` 和 `sample-trees` 的各行，加进边缘和中继两层 map 的 `$huahai_farm_route_allowed`；每层改前备份，`nginx -t` 通过再 `nginx -s reload`。旧代码遇到新路径只回 404，先加没有影响；反过来先发网页，有权登记的人在基地页从“更多”打开“摄像头”时，会看到“摄像头资料没有读取成功”；已经登记过相机的基地，一打开基地页就会看到。和第 24 章的 2 条路由同批上线时可以一次加完。

然后按 `docs/operations/deploy-script.md` 发后端和网页（这时主机上还没有这两个单元，`check` 会打印“可选单元 …：未安装，本次不管它”）：

```bash
python3 scripts/release/deploy.py check --migrations-applied --nginx-done --deploy-reviewed --l2-approved
python3 scripts/release/deploy.py backend --name orchard-camera --migrations-applied --nginx-done --deploy-reviewed --l2-approved          # dry-run，看清改动
python3 scripts/release/deploy.py backend --name orchard-camera --migrations-applied --nginx-done --deploy-reviewed --l2-approved --yes
```

每个参数都是人工确认，没做到就不能带：`--migrations-applied` = 25.3 已在生产执行；`--deploy-reviewed` = 已核对单元和环境文件示例；`--l2-approved` = 用户已批准。
农事路由加好了就可以带 `--nginx-done`。盒子用的三个设备入口到 25.8 才加，在那之前一律返回 404，这时还没有盒子传图，原有功能不受影响。
如果这次发布还带着别的 nginx 改动，那些要先改好。

网页照常发布。然后装单元（第一份 drop-in 要人工放，发布脚本靠它认出单元已装）：

```bash
R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin); cat "$R/RELEASE-SHA.txt"   # 应是这次发布的提交
test -f "$R/src/huahai_iot_farm/camera_intake_app.py" || echo "线上 release 没有收图代码，停"
last=$(ls -1 /etc/systemd/system/huahai-iot-admin.service.d | grep '\.conf$' | LC_ALL=C sort | tail -n1)
for u in huahai-camera-intake huahai-farm-camera-routine; do
  install -m 0644 "$R/deploy/farm/$u.service.example" "/etc/systemd/system/$u.service"
  install -d -m 0755 "/etc/systemd/system/$u.service.d"
  install -m 0644 "/etc/systemd/system/huahai-iot-admin.service.d/$last" "/etc/systemd/system/$u.service.d/$last"
done
cat "/etc/systemd/system/huahai-iot-admin.service.d/$last"   # 只有 [Service]、WorkingDirectory=、EnvironmentFile= 三行，不含别的服务的口令
install -m 0600 -o huahai-iot-admin -g huahai-iot-admin "$R/deploy/farm/farm-camera-routine.env.example" /etc/huahai-iot-admin/farm-camera-routine.env
sed -i 's/^HUAI_FARM_TASK_INTERVAL_SECONDS=$/HUAI_FARM_TASK_INTERVAL_SECONDS=300/' /etc/huahai-iot-admin/farm-camera-routine.env
```

两个单元 `ExecStart` 的路径若和线上平台环境不同，先换掉，再启动：

```bash
systemctl daemon-reload
systemctl enable --now huahai-camera-intake huahai-farm-camera-routine
systemctl is-active huahai-camera-intake huahai-farm-camera-routine     # 都是 active
journalctl -u huahai-camera-intake -u huahai-farm-camera-routine -n 50 --no-pager      # 没有 Traceback
```

- 收图单元的 `UMask` 是 `0027`，和其他单元的 `0077` 不同，不要改成一样：改了照片就成了 0600，后台看不到图。
- 两个单元都在发布脚本的可选单元清单里（`OPTIONAL_UNITS`）：放好上面这第一份 drop-in 之后，以后每次发布或回滚后端都由脚本自动切 release、只 `try-restart`，不作为闸门，不用再手工换；回滚目标里没有摄像头代码时脚本会停掉它们。摘要里各有一行状态，不是 active 时自己看日志。

### 25.7 农事接口读照片

1. `/etc/huahai-iot-admin/farm-api.env` 加一行（改前留 `.bak`）：`HUAI_FARM_CAMERA_STORAGE_ROOT=/data/huahai-camera/photos`。
2. 农事的 drop-in 不用改。不加 `RequiresMountsFor=/data`：照片目录单独出问题时只影响看照片（回 503，日志有一条警告），后台照常启动，目录恢复后不用重启。**整个 `/data` 没挂上时后台仍然起不来**：各次发布的 `api.env` 和数据库数据都在 `/data`，这一点和摄像头无关。也不加 `ReadWritePaths`：后台只读照片。
3. 加组并重启（不重启不生效）：

   ```bash
   usermod -aG huahai-camera-intake huahai-iot-admin
   systemctl daemon-reload && systemctl restart huahai-iot-admin
   curl -s -o /dev/null -w '%{http_code}\n' 127.0.0.1:8081/healthz                                  # 200，不是就恢复 .bak 再重启
   runuser -u huahai-iot-admin -- test -r /data/huahai-camera/photos && echo 可读
   runuser -u huahai-iot-admin -- test -r /var/lib/huahai-camera-intake/keys || echo 读不到钥匙目录   # 应打印这一句
   ```

### 25.8 两层 nginx 的设备入口

先中继、后边缘。**只把示例里“摄像头收图（第25章）”下面的三个 `location` 加进现网 vhost，不整份替换**；位置在已有的设备下载 `location` 之后、`location /api/iot/control/ { return 404; }` 之前。

| 层 | 示例 | 转到 |
|---|---|---|
| 中继 | `deploy/farm/nginx-admin-relay-farm-vhost.conf.example` | `127.0.0.1:8097` |
| 边缘 | `deploy/farm/nginx-admin-edge-farm-vhost.conf.example`（`<中继内网IP>` 换成现网值） | 中继 `18081` |

每层改前备份原文件，改后 `nginx -t` 通过再 `nginx -s reload`。
加了之后 `scripts/patch_sensor_nginx_routes.py` 不能再对这两份 vhost 使用：它只认一个设备 `location`，会报 `CONTROL_LOCATION_DUPLICATE` 并停下，不会改文件。

### 25.9 核对

```bash
P=/api/iot/control/v1/devices/test-node-01/camera-plan
curl -s -w ' %{http_code}\n' "http://127.0.0.1:8097$P"           # 401 或 403，带 reason_code
curl -s -w ' %{http_code}\n' "https://<后台域名>$P"               # 同上；返回 404 说明漏了一层
curl -s -o /dev/null -w '%{http_code}\n' "https://<后台域名>/api/iot/control/v1/devices/test-node-01/other"   # 404
```

在电脑后台登记相机后，等 `camera-routine` 跑过一轮再让盒子传图：公司还没有系统任务身份时，收图服务返回 503 `NOT_READY`。
收到第一张后核对：`ls -l /data/huahai-camera/photos` 里文件是 `-rw-r-----`、属主收图账号；后台能打开这张照片；原来盒子的配置下载和数据上报照常。再核对后台账号读得到收图账号写的文件：

```bash
f=$(ls /data/huahai-camera/photos | head -1); runuser -u huahai-iot-admin -- head -c 3 "/data/huahai-camera/photos/$f" | od -An -tx1      # ff d8 ff
```

**停用一台装了相机的盒子时，先在后台把它的相机拆除**，否则基地页会一直显示“没收到”和“掉线”。
**停用地块时，先停用对着它的视角**：盒子装在别的地块上时，系统不会拦，照片会继续入库。
执行过 120 之后，不要再单独重跑 090、094、102：它们会把文件用途改回旧的清单，去掉摄像头那三种。

**磁盘空间。** 照片和数据库在同一块盘（`/data`），照片存满会让数据库停写。剩余不到 10 GB 时收图服务先不收（领单回 503 `UNAVAILABLE`，日志有一条 error），照片留在盒子里，等清出空间再传。**要在 7 天内清出来**：拍摄超过 7 天的照片会被拒收，盒子会丢掉。一片果园第一年约 11–17 GB；每接一片前先看 `df -h /data`，不够就先扩盘或清旧备份（`/data/backups`）。

照片文件不在数据库备份里，要单独备份。

### 25.10 回退

先停收图、再撤入口，照片和数据都留着，**通常做到第 3 步就够了**：

1. `systemctl disable --now huahai-camera-intake huahai-farm-camera-routine`。
2. 两层 nginx 撤掉三个 `location`（先边缘、后中继），各自 `nginx -t` 通过后 reload。盒子的照片留在自己卡里。
3. 需要时把后端和网页退回上一版；去掉 `farm-api.env` 的 `HUAI_FARM_CAMERA_STORAGE_ROOT`，`gpasswd -d huahai-iot-admin huahai-camera-intake`，重启 `huahai-iot-admin`。
4. 确实要删数据库对象时，代码必须已经退回。先按 25.3 第 1、2 步备份、记下历史契约，再确认下面五个数都是 0。有一个不是 0 就停在这里，不做数据库回退（120 一定会被拒绝，那时 122、121 却已经退掉了）：

   ```sql
   SELECT (SELECT count(*) FROM farm.cameras), (SELECT count(*) FROM farm.sample_trees), (SELECT count(*) FROM farm.camera_schedules), (SELECT count(*) FROM farm.camera_uploads),
          (SELECT count(*) FROM farm.media_assets WHERE upload_purpose IN ('CAMERA_PHOTO', 'CAMERA_THUMB', 'SAMPLE_TREE_PHOTO'));
   ```

   **先删登录账号 `huahai_camera_intake_login`**：它还在时，121 的回退会报错让人先删它，删了才会接着 `DROP ROLE huahai_camera_intake`。收图服务必须已经停了（第 1 步）：

   ```bash
   pgdb huahai_iot <<'SQL'
   REVOKE CONNECT ON DATABASE huahai_iot FROM huahai_camera_intake_login;
   DROP ROLE huahai_camera_intake_login;
   SQL
   ```

   25.3 试跑用的临时库 `huahai_iot_restore_test` 若还在，也要先删掉：角色是整个实例共用的，那个库里还有授给它的权限时删不掉。
   然后按 **122 → 121 → 120** 执行，完成后契约两列仍要相同：

   ```bash
   ( for f in 122_camera_routine_scope 121_orchard_camera_intake 120_orchard_camera_registry; do
       pgdb huahai_iot < "$S/sql/baseline/next/rollback/${f}_down.sql" || exit 1
     done ) && echo 回退执行完成
   ```

   三个脚本拒绝执行时什么都不删：122 只要求执行账号能改 `huahai_owner` 的对象；121 在还有照片或上传单（含作废的）、或 `huahai_camera_intake` 还有登录账号时拒绝，只剩轮次和“没拍到”的上报时不拒绝、会一并删掉；120 在相机、视角、样本树、拍照计划四张表有数据，或还有三种摄像头用途的文件时拒绝。120、121 还要求执行账号能绕过行级安全。被拒绝就停，不要为了回退去清数据。
   删了登录账号之后要重新启用，从 25.3 的迁移和 25.4 的建账号重新做。系统账号、`/etc/huahai-camera-intake` 和钥匙目录留着无害，确定不用后再删。
   130 及以后的迁移不用动。

## 26. 基地与设备重做 第 2–4 步（迁移 134–147，2026-12-18 已上线）

**2026-12-18 已按本章上线**：main `8239321e`，后端 `farm-20261218-device2`，网页发布名 `device2-web`。迁移 12:28–12:29 做完，每条 0.5–3.2 秒，145 等锁一次、重试就过。两个 MQTT 服务的 drop-in 实际叫 `zzzzzzzz-device2-20261218.conf`（provision 已有 `zzzzzz-`、`zzzzzzz-` 开头的两个）。三个盒子服务仍在 `farm-20261215-ed2`。还没做的：26.6 加平台名单、真盒子试装。下面的命令已换成上线时实际用的名字。

设备页、盒子页、新的加盒子和加探头、取下、换盒、换新盒子、平台运维三页、盒子凭据自动续一年。属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 20 章开头定义的 `pgdb` / `pgdump` / `pgtoc`。
计划见 `docs/plans/DEVICE_MANAGEMENT_STEPS234_PLAN_20261216.md`，设计见 `docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md`。

**顺序：26.1 检查 → 26.2 备份、临时库试跑 → 26.3 迁移 → 26.4 nginx 两层 → 26.5 后端，马上切两个 MQTT 服务，再发网页 → 26.6 加平台名单 → 26.7 验收。** 线上的上一版是 `farm-20261217-weather-co2`。

取文件（同 25.3，从发布提交打包，解开的目录记作 `$S`）：

```bash
# 本机仓库
git archive --format=tar <发布提交> sql/baseline/next scripts deploy src > device2-<日期>.tar
# 传到物联网主机后（root）
S=/data/import/device2-<日期>; install -d -m 0700 "$S" && tar -xf device2-<日期>.tar -C "$S"
```

### 26.1 上线前检查（只读）

```bash
B=/data/backups/huahai-device2-$(date +%Y%m%d); install -d -m 0700 "$B"
set -o pipefail
pgdb huahai_iot < "$S/scripts/release/checks/device_redesign_preflight.sql" | tee "$B/check-before.txt" && echo "跑完了"
```

**看到第 18 项和“跑完了”才算跑完**，中途报错后面的项就没查。一共 18 项，每项上面写着什么算正常、看到什么要停。输出带公司和盒子编号，只留在服务器上。

| 停下，先查清 | 处理完再往下走 | 记下来，不挡上线 |
|---|---|---|
| 1 历史合同不是 `t`、账号绕不过行级安全 | 3 有长事务 | 6 停在 PENDING 的旧登记 |
| 2 迁移停的位置不对 | 4 有装到一半的盒子、没处理完的凭据申请 | 7 装在别的基地的盒子 |
| 5 有盒子三处到期时间不一致 | 5 有失败的撤销 | 8、9、10、14、15 |
| 11 型号缺这一版，或各公司内容不同（停用的探头也算） | 12 出处里有公司名、盒子编号：另建干净的一版 | 17 没归到塘的读数 |
| 18 取消后重装、平台还没认新轮次的盒子：没通电的先别通电，还在联系的先查清 | 13 有后台授权、不是公司成员、也不是平台超管的账号里，还要做安装的（超管不受影响） | 16 现在会跳过，试跑之后再看 |

2026-12-17 按主线 `e30c18e` 查过一遍：没有要停的。第 11 项里 `koi-demo` 的“公司里有这一版”是 `f`，它是演示盒子自带的假型号，不用管，也不要加进平台名单。发布当天要重新查。

发布前再核对：线上 `RELEASE-SHA.txt` 是 `origin/main` 的祖先；`farm-20261215-ed2/platform/RELEASE-SHA.txt` 以 `2c96f62` 开头（26.5 的兼容结论是拿它比出来的）。

### 26.2 备份，临时库试跑

```bash
pgdump > "$B/huahai_iot-before-134.dump" \
  && pgtoc < "$B/huahai_iot-before-134.dump" > "$B/huahai_iot-before-134.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-134.toc") 行目录"
```

把备份完整路径记进部署记录。恢复到临时库 `huahai_iot_restore_test`，**不要照第 12 节加 `--no-owner --no-acl`**：去掉属主和授权后历史合同一定是 `f`，试跑就没有意义（本机试过：不加是 `t`，加了是 `f`）。

先看临时库在不在，第 12、25 章用的也是这个名字。已经在就再看有没有人连着，两边都核对没人用了才删：

```bash
pgdb huahai_iot -Atc "SELECT datname, (SELECT count(*) FROM pg_stat_activity a WHERE a.datname = d.datname) AS 连着几个 FROM pg_database d WHERE datname = 'huahai_iot_restore_test'"      # 没有输出：不存在，直接建
droptest() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" dropdb -U huahai_owner huahai_iot_restore_test'; }      # 还有人连着会报错，不会删
```

```bash
docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" createdb -U huahai_owner huahai_iot_restore_test'
docker exec -i "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore --exit-on-error -U huahai_owner -d huahai_iot_restore_test' < "$B/huahai_iot-before-134.dump"
```

把 26.3 的命令里 `DB=huahai_iot` 换成 `DB=huahai_iot_restore_test` 跑一遍，记下每条用了几秒，再跑一次检查脚本：第 2 项全是 `t`（122 不在表里）；第 16 项有结果的盒子逐台和现场核对，对不上就停；第 18 项要没有结果（2026-12-17 线上查过是 0 行），有就停下查清：147 之后平台只认这种盒子的新轮次，还在用旧轮次联系的会被拒绝。

试跑完执行 `droptest` 删掉临时库：里面是整份线上数据。

### 26.3 迁移（在代码之前）

一条一条执行，**每条前后合同都要是 `t`，指纹都和 26.1 记下的一样**：

```bash
DB=huahai_iot
step() {
  local before after; before=$(pgdb "$DB" -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()") || return 1
  case "$before" in t\|*) ;; *) echo "执行前合同不对，停：$before"; return 1;; esac
  time pgdb "$DB" < "$S/sql/baseline/next/$1.sql" || { echo "$1 没有执行成功，停"; return 1; }
  after=$(pgdb "$DB" -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()")
  [ "$before" = "$after" ] && echo "$1 完成，合同没变" || { echo "$1 执行后合同变了，停：$after"; return 1; }
}
step 134_device_read_facts
```

| 顺序 | 迁移 | 要先有 | 锁住什么 | 执行后看（都应是 `t`） |
|---|---|---|---|---|
| 1 | `134_device_read_facts` | 132 | 接入事件表，不碰收数 | `to_regprocedure('farm.device_box_facts(uuid[])') IS NOT NULL` |
| 2 | `135_device_box_records` | 130 | 校准、程序发布几张表，不碰收数 | `to_regprocedure('farm.device_box_records(uuid)') IS NOT NULL` |
| 3 | `136_rename_gateway` | | 没有 | `to_regprocedure('iot.set_gateway_display_name(uuid,text)') IS NOT NULL` |
| 4 | `137_station_stop_installed_boxes` | | 没有 | `to_regprocedure('farm.station_gateways(uuid)') IS NOT NULL` |
| 5 | `138_gateway_install_restart` | 130、132；没有装到一半的盒子 | 没有 | `to_regprocedure('farm.gateway_unfinished_unit(uuid)') IS NOT NULL` |
| 6 | `139_sensor_model_platform` | | 账号、公司、型号草稿短暂不能写 | `(SELECT count(*) = 0 FROM iot.sensor_template_platform)` |
| 7 | `140_weather_auto_points` | 139 | 盒子、基地、设置版本短暂不能写 | `to_regclass('farm.alert_weather_auto_points') IS NOT NULL` |
| 8 | `141_device_platform_ops` | 134、138、139 | 凭据两张表短暂独占，收数会等一下 | `to_regprocedure('farm.gateway_credential_states()') IS NOT NULL` |
| 9 | `142_collection_probe_removal` | | 设备登记表短暂独占，并扫一遍 | `to_regprocedure('farm.collection_probe_plan_span(uuid)') IS NOT NULL` |
| 10 | `143_box_configuration_gap` | 131、139 | **盒子、基地、测点、设置几张表都独占，收数停到它提交** | `EXISTS (SELECT 1 FROM iam.permissions WHERE permission_code = 'sensor:move')` |
| 11 | `144_device_replacements` | 136 | 公司表短暂不能写 | `to_regclass('farm.device_replacements') IS NOT NULL` |
| 12 | `145_station_level_box` | 137、138、139、143 | **塘和地块的单元表读写都挡，页面和收数等到它提交**；设置版本表不能写，正好有人存设置可能报错，重试即可 | `to_regprocedure('farm.ensure_station_unit(uuid)') IS NOT NULL` |
| 13 | `146_mqtt_credential_renewal` | 138、141 | 盒子表、凭据申请表短暂不能写，收数会等一下 | `to_regprocedure('iot.mqtt_extend_identity_auto(uuid)') IS NOT NULL` |
| 14 | `147_box_reinstall_control` | 132、134、141 | 装机会话表短暂独占，正在打招呼的盒子和装机页面等它提交，不碰收数 | `to_regprocedure('farm.gateway_shown_serial(uuid,text)') IS NOT NULL` |

- 锁是本机逐条量的。空库上每条不到 0.3 秒；**线上要多久没有量过**，以 26.2 试跑的时间为准。143 超过 5 秒就挑没人装设备的时候做；执行前再跑一次检查脚本第 3 项。盒子断着时数据留在盒子里，连回来会补传。
- 每条都是单个事务，等锁最多 5 秒。等不到会报 `lock timeout`，什么都没改，过一会儿重跑即可。
- 143 在前、145 在后，回退反过来。两条改的函数没有重叠；145 改的 6 个函数，134–147 里别的迁移也都不动。145 本机不到 1 秒。
- 137、138、139、143、145、146、147 会核对线上函数的原文，不一致就报“被拒绝”并整个撤销。**停下查原因，不要改脚本硬跑。**
- **134–147 都要在新代码之前**：新的农事代码启动时核对它们（147 不核对），缺一个就起不来。旧代码在新迁移上照常跑，只有四处变化：
  - 137 之后，停用基地按新规则拦。盒子装在别的基地时报 `STATION_GATEWAYS_INSTALLED_ELSEWHERE`，旧后端不认识这个原因，旧页面说不清为什么停不了。
  - 139 之后，旧页面里发布型号只剩平台人员能做。
  - 146 之后，新批准的凭据就是一年，不再是 30 天。
  - 147 之后，取消后重装的盒子收得到设置，连着“当场读一次”不再失败，页面上的机身编号是盒子自己报的。都靠改数据库函数，下发、装机、下载三个服务不用换。
- **134 或 141 重跑过，要接着重跑 147**，不然机身编号又变回 `platform:` 开头的。
- 147 执行的前后一瞬间，旧的下发服务一直在跑：

  | 那一瞬间正在做的事 | 结果 |
  |---|---|
  | 盒子正在打招呼 | 已经开始的按旧规则做完，后来的最多等到它提交，按新规则走。函数名、参数、返回都没变，服务不用重连 |
  | 在用的盒子 | 轮次和平台记的一样，前后都放行；命令序号不动 |
  | 已经发出去、还没回结果的“当场读一次”和改地址 | 按当时记下的序号对结果，照样收得进来 |
  | 执行后发出去的第一条 | 序号空一个。盒子只要求比上一条大，新旧盒子程序都认；保存设置、升级程序接着往下用，不受空号影响 |
  | 等锁超过 5 秒 | 报 `lock timeout`，什么都没改，重跑即可 |

- **线上有取消后重装、还没收到设置的盒子时，先执行 147 再让它通电**：147 之前，这种盒子一联系，下发服务就会退出，所有盒子都收不到设置。检查脚本第 18 项列的就是这种盒子，正式执行 147 之前再看一次。
- 已经执行过的 090、094、102 不要重跑：会把文件用途改回旧清单，去掉摄像头那三种。

### 26.4 nginx 两层

**线上只加下面列出的 23 行，不要拿示例整份覆盖线上的文件。** 边缘、中继都要加，各自备份原文件，`nginx -t` 通过再 reload。旧代码遇到新路径只回 404，先加没有影响。`scripts/patch_sensor_nginx_routes.py` 不会带上这些行。

加进 `$huahai_farm_route_allowed`（8 行）：

```nginx
    "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/device-board/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$" 1;
    "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/device-replacements$" 1;
    "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/device-replacements/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$" 1;
    "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/device-replacements/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/continue$" 1;
    "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/device-replacements/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/cancel$" 1;
    "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/collection/gateways/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/configuration-syncs$" 1;
    "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/collection/sensor-assets/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/relocations$" 1;
    "~^POST:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/collection/sensor-assets/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/removals$" 1;
```

加进 `$huahai_farm_admin_route_allowed`（3 行，漏了 `station-place` 就选不了“基地气象站”）：

```nginx
    "~^POST:/api/iot/admin/v1/gateway-onboardings/lookup$" 1;
    "~^POST:/api/iot/admin/v1/gateway-onboardings/station-place$" 1;
    "~^POST:/api/iot/admin/v1/gateway-onboardings/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/restart$" 1;
```

加进 `$huahai_admin_route_allowed`（12 行）：

```nginx
    "~^POST:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/address-changes/[A-Za-z0-9_.:-]{1,128}/apply$" 1;
    "~^PATCH:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/name$" 1;
    "~^GET:/api/iot/admin/v1/sensor-model-requests$" 1;
    "~^POST:/api/iot/admin/v1/sensor-model-requests$" 1;
    "~^GET:/api/iot/admin/v1/device-platform/sensor-models$" 1;
    "~^POST:/api/iot/admin/v1/device-platform/sensor-models$" 1;
    "~^PATCH:/api/iot/admin/v1/device-platform/sensor-models/[A-Za-z0-9_.:-]{1,128}/[A-Za-z0-9_.:-]{1,128}$" 1;
    "~^GET:/api/iot/admin/v1/device-platform/sensor-model-requests$" 1;
    "~^PATCH:/api/iot/admin/v1/device-platform/sensor-model-requests/[A-Za-z0-9_.:-]{1,128}$" 1;
    "~^GET:/api/iot/admin/v1/device-platform/gateway-versions$" 1;
    "~^GET:/api/iot/admin/v1/device-platform/gateways$" 1;
    "~^POST:/api/iot/admin/v1/device-platform/gateways/[A-Za-z0-9_.:-]{1,128}/actions$" 1;
```

发完后端再核对，不登录访问三个 map 各一条，都应是 401，**404 说明漏了一层**：

```bash
U=00000000-0000-4000-8000-000000000000
for p in farm/v1/organizations/$U/device-board/$U admin/v1/device-platform/gateways; do
  curl -s -o /dev/null -w "%{http_code} $p\n" "https://<后台域名>/api/iot/$p"; done
curl -s -o /dev/null -w '%{http_code} lookup\n' -X POST "https://<后台域名>/api/iot/admin/v1/gateway-onboardings/lookup"
```

POST 那条返回 403 也算通。

### 26.5 换代码：后端 → 两个 MQTT 服务 → 网页

```bash
F="--migrations-applied --nginx-done --deploy-reviewed --l2-approved"
python3 scripts/release/deploy.py check $F          # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name device2 $F          # dry-run，看清改动；加 --yes 才执行
```

**发布脚本不切 `huahai-mqtt-provision` 和 `huahai-mqtt-expiry`**，它们还在 `/opt/huahai-iot-platform` 的旧版上。后端一好就切，切完再发网页：

```bash
for u in huahai-mqtt-provision huahai-mqtt-expiry; do systemctl cat $u.service; done      # 先看线上实际写法
grep -n PYTHONPATH /etc/huahai-mqtt/provisioner.env /etc/huahai-mqtt/approval-provisioner.env      # 应无输出
systemctl show -p DropInPaths huahai-mqtt-provision      # 装机开关在其中一个 drop-in 引入的环境文件里
grep -h '^HUAI_GATEWAY_ONBOARDING_ENABLED=' /etc/huahai-mqtt/approval-provisioner.env /etc/huahai-gateway-onboarding/onboarding.env      # 应为 true（线上在后一个文件）
R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin); cat "$R/RELEASE-SHA.txt"          # 这次的提交
runuser -u huahai-mqtt-provisioner -- env PYTHONPATH="$R/src" /opt/huahai-iot-platform/.venv/bin/python -B \
  -c 'import huahai_iot.mqtt_provision_worker, huahai_iot.mqtt_identity_expiry; print("能导入")'      # 用旧的运行环境跑新代码，报错就停
for u in huahai-mqtt-provision huahai-mqtt-expiry; do
  install -d -m 0755 /etc/systemd/system/$u.service.d
  printf '[Service]\nWorkingDirectory=%s\nEnvironment=PYTHONPATH=%s/src\n' "$R" "$R" > /etc/systemd/system/$u.service.d/zzzzzzzz-device2-20261218.conf      # 名字要排在目录里已有文件后面
done
systemctl daemon-reload
for u in huahai-mqtt-provision huahai-mqtt-expiry; do systemctl show -p WorkingDirectory -p Environment -p DropInPaths $u.service; done
```

- 环境文件里有 `PYTHONPATH` 时，它会盖过 drop-in，要改那个文件。目录里已有排在这个文件后面的文件时，换一个更靠后的名字。`ExecStart` 若写了旧版脚本的完整路径，也要一起换。
- `HUAI_GATEWAY_ONBOARDING_ENABLED` 不是 `true` 时，取消或过期的装机没有人收尾，要先加上。
- 两个都由定时器拉起（5 秒、30 秒一次），不用重启，下一次就是新代码。等一分钟看日志：

  ```bash
  journalctl -u huahai-mqtt-provision -u huahai-mqtt-expiry --since '-2 min' --no-pager
  ```

  到期服务应有 `"operation":"mqtt_expiry"`，带 `renewed_count`，`failed_count` 是 0。没有 `renewed_count` 说明还是旧代码。
- 不切的后果：凭据不会自动续；过期后人工延长的盒子连不回来；重新开始装到一半又取消时，旧的凭据服务可能每 5 秒报一次错，挡住所有盒子开通凭据。
- **以后的发布也不会带它们**，它们一直用这次的 release 目录，这个目录不能删。

```bash
python3 scripts/release/deploy.py web --name device2-web $F          # 同样先 dry-run，再加 --yes
```

**哪些服务换，哪些不换**（2026-12-17 从线上列出来的；发布前用下面的命令再列一次，多出来的先查清）：

```bash
systemctl list-unit-files 'huahai-*.service' --no-legend | awk '{print $1}' | grep -v '@' \
  | while read -r u; do echo "$u $(systemctl show -p WorkingDirectory --value "$u")"; done
```

| 怎么处理 | 服务 | 在哪个目录 |
|---|---|---|
| `deploy.py` 换 | `huahai-iot-admin`，`huahai-farm-` 开头的 evaluate、notifications、quality-reports、weather、lab-documents、pond-map、koi-routine、market-export、water-analysis、koi-scoring、kb-recognition、ai-reports、camera-routine，`huahai-billing`、`huahai-camera-intake` | 这次的目录；运行环境仍是 `farm-20261107/.venv` |
| 手工换（上面） | `huahai-mqtt-provision`、`huahai-mqtt-expiry` | 这次的目录；运行环境仍是 `/opt/huahai-iot-platform/.venv` |
| 不换 | `huahai-gateway-onboarding`、`huahai-config-dispatch`、`huahai-config-download` | `farm-20261215-ed2` |
| 不换 | `huahai-mqtt-ingest`、`huahai-channel-worker`、`huahai-farm-source`、`huahai-lab-egress` | `farm-20261107` |
| 不换 | `huahai-history-indexer` | `/opt/huahai-history-indexer-20261108` |
| 不换 | `huahai-iot`、`huahai-document-worker`、`huahai-iot-read-proxy`、`huahai-screen-auto-publication`、`huahai-tcp-pilot` | `/opt/huahai-iot-platform` |
| 不用管 | 检查类和一次性任务，平时不在跑 | |

**`farm-20261107`、`farm-20261215-ed2`、`/opt/huahai-iot-platform` 都不能删。** 不换是因为这次没有改它们的功能，和新迁移也兼容。装机、下发、下载三个服务用主线旧代码连迁移后的本机库实跑过；**其余的没有实跑**，依据是读代码、查本机数据库权限。`/opt/huahai-iot-platform` 里的确切版本也没核对，是按现在的源码看的：

| 服务 | 依据 |
|---|---|
| `huahai-gateway-onboarding` | 它会用到的文件里，新旧只差 `gateway_onboarding_service.py` 的收尾函数（只有凭据服务调用）和 `mqtt_identity.py` 新增的函数。读写的表没有改列、没有删列。它改凭据申请时会触发 146 改过的触发器，要调用的新函数已授权给它 |
| `huahai-config-dispatch`、`huahai-config-download` | 直接用到的程序发布、配置下发、改地址几个文件新旧一样。146 的触发器新函数没有授权给它们，但它们对凭据两张表只有加行锁用的权限，不修改，触发器不会跑；本机用它们的数据库角色加行锁成功。147 改的就是它们调用的函数，签名不变；2026-12-17 用主线旧代码连本机库实跑过取消后重装、连着当场读、改地址，开着服务执行、回退、再执行 147 也没中断，见验收记录第 4 节 |
| `huahai-mqtt-ingest` | 对凭据两张表只有加行锁用的权限，代码里也不改它们，146 的触发器不会跑 |
| `huahai-history-indexer` | 只调 `farm.history_process_batch`，靠历史合同核对，合同每条迁移前后都查 |
| `huahai-document-worker` | 139 改的是上传、排队、型号草稿那几个函数，它调用的 `service_rpc.sensor_document_extraction_*` 没有改 |
| `huahai-iot-read-proxy` | 只读时序库，不连这个数据库，134–147 碰不到它 |
| `huahai-lab-egress`、`huahai-farm-source` | 只用化验资料的表和 `farm.lab_dispatch_*` 函数，都没改过；`huahai-farm-source` 另外读公司表，139、144 只是让新表引用它，没有改它的列 |
| 其余几个 | 没有直接调用 134–147 改过的函数；用到的表没有删列、改列 |

上线后用一台在用的盒子发一次设置，上传一份说明书识别一次，作为实际核对。

### 26.6 上线后马上做：加平台名单

迁移不带任何型号。**名单没加之前，没用过某个型号的公司选不到它；气象型号没加，新装的气象探头不会自动算作基地气象。**

1. 平台人员打开“平台运维 → 探头型号”，按 26.1 第 11 项的表，把在用的型号一个不漏地“加到平台名单”。厂家是“待人工确认”的，加入时当场填好。厂家保存后不能改，填之前核对。
2. 气象型号的“用在哪”要选气象。**2026-12-17 新发布的带二氧化碳的 `RS-FSXCS-N01-3HP` 也要加**，它还没有盒子在用时第 11 项里看不到。
3. 第 12 项列出来的版本不要加。给型号建新版后，旧版要手动关掉。
4. 用一家没用过的公司打开“加探头”，能选到这些型号。
5. 再跑一次检查脚本，存成 `$B/check-after.txt`。和前一份比：第 5 项没有新的不一致；第 15 项原有的测点一个不少，没有重复的来源；第 16 项逐台处理。

**要告诉用户的：**

- 旧的更正、撤销留下的差额，现在会显示成“设置没发”，核对后点同步。
- 停在 PENDING 的旧登记，看第 6 项的“有装机记录”：没有的，要用就重新走“加盒子”，不用就在“接入排查”里隔离；有的，“接入排查”里没有隔离按钮，去盒子页接着装或报废。
- 有后台授权、不是公司成员、也不是平台超管的账号，用不了“加盒子”“加探头”。平台超管不受影响，不用加进公司。只有盒子维护权限的人，不能再试读和改地址。
- 气象站盒子现在可以直接装在基地上，不用再挂到塘或地块；原来装在塘里、地块里的不动。基地上的盒子只能接平台名单里“用在气象”的型号，所以上面第 2 条要先做完。
- 权限“加探头与接入新传感器”改名叫“加探头”，143 里一起改；谁有、谁没有不变。
- 只管部分塘的设备员，只看得到自己范围内的维修单。待核对的读数只列最近 31 天。
- 写型号的“资料出处”时不要写公司名和盒子编号，别的公司看得到。

### 26.7 验收和看日志

真盒子逐条做，**没做的写“没验”**：

- [ ] ED1、ED2 各装一台，各加一只探头，中间拔一次 USB；ED2 第 2 路也加一只
- [ ] ED1、ED2 各发一次没有探头的设置
- [ ] 当场读一次；改一次地址（要先停用探头的型号，按页面提示做）
- [ ] 在用的盒子认到一半拔掉 USB、不断电，看它会不会自己恢复上报
- [ ] 从列表点“接着装”，故意插另一台，应被拦住
- [ ] 没装完就拆回；取消后重新开始装
- [ ] 换一台新盒子；取下一只探头；探头换到另一台盒子
- [ ] 拆回再装回同一个基地，不重写程序也能自己上线
- [ ] 手动输机身编号；更正机身编号；控制暂停和重新确认
- [ ] 凭据到期 → 延长 → 盒子连回来；换过密码后旧密码连不上
- [ ] 两条存设置的路各走一次：平台人员加一只探头，设备员加一只探头，都等到看见读数（本机用假盒子走过，见验收记录）
- [ ] 保险账号看一遍；手机宽度看一遍设备页、盒子页、加盒子、加探头、基地页的“更多”

日志连续看 30 分钟，当天晚上和第二天各再看一次：

```bash
journalctl --since '-30 min' --no-pager -u huahai-iot-admin -u huahai-farm-evaluate -u huahai-history-indexer \
  -u huahai-mqtt-ingest -u huahai-mqtt-provision -u huahai-mqtt-expiry \
  -u huahai-gateway-onboarding -u huahai-config-dispatch -u huahai-config-download \
  | grep -E 'CONTRACT_REQUIRED|MIGRATION_REQUIRED|Traceback|MQTT_REQUEST_FAILED|permission denied'      # 应无输出
systemctl is-active huahai-history-indexer huahai-mqtt-ingest huahai-gateway-onboarding huahai-config-dispatch huahai-config-download
pgdb huahai_iot -Atc "SELECT now() - to_timestamp(max(observed_at_ms) / 1000.0) FROM iot.channel_public_latest"      # 几分钟以内
```

盒子的消息被丢掉或被拒绝时（147 之后），数据库日志里有一句，正常消息不写：

```bash
docker logs --since 30m "$PGC" 2>&1 | grep -oE 'HUAI_CONTROL_DROP reason=.*' | sort | uniq -c
pgdb huahai_iot -Atc "SELECT gateway_code FROM iot.gateways WHERE gateway_id = '<上面的 gateway_id>'"
```

| reason | 意思 |
|---|---|
| `CONTROL_EPOCH_MISMATCH` | 盒子报的安装轮次不是平台现在认的：重装没写进去，或者装到一半取消过 |
| `IDENTITY_NOT_ACTIVE` | 凭据到期、停用，或基地、公司停用了。`gateway_id=unknown` 是平台没登记过 |
| `BOX_CLOCK_WRONG` | 盒子时钟不准（慢 10 秒就会这样），当场读和改地址的结果被丢，页面只说没有回应 |
| `BOX_RESTARTED`、`RESULT_LATE`、`RESULT_NOT_WAITING` | 盒子中途重启；结果来晚了；这一条已经收过或已经到点。偶尔有不用管 |
| `HELLO_INVALID`、`ACK_INVALID`、`RESULT_INVALID`、`CONTROL_NODE_MISMATCH` | 内容不合规矩，查盒子程序 |

`huahai-history-indexer` 遇到合同不对会自己停下，不是 active 就查合同。再看 `huahai-farm-evaluate` 每轮的用时有没有明显变长：气象探头还没有读数时，每轮会多查一次。

### 26.8 回退

**先退代码，迁移尽量留着。** 旧代码在 134–147 上能跑，多数情况退到第 3 步就够了。

**退之前先做：把换到一半、装到一半的收掉。** 换新单的页面和接口只有新版有，退了以后接不下去也取消不了；重新开始过的装机，旧页面也接不下去。

```bash
pgdb huahai_iot <<'SQL'
SELECT (SELECT count(*) FROM farm.device_replacements WHERE state = 'OPEN') AS "没换完的换新单",
  (SELECT count(*) FROM iot.gateway_onboardings WHERE phase NOT IN ('READY', 'CANCELLED', 'EXPIRED')) AS "没收尾的装机",
  (SELECT count(*) FROM iot.mqtt_credential_renewals r JOIN iot.mqtt_identities i ON i.approval_id = r.approval_id AND i.expires_at = r.new_expires_at
    WHERE i.status = 'ACTIVE' AND r.broker_enable_needed AND r.broker_enabled_at IS NULL AND i.expires_at > clock_timestamp()) AS "延长后还没启用的账号";
SELECT r.replacement_id AS "换新单", r.organization_id AS "公司编号", o.gateway_code AS "旧盒子", n.gateway_code AS "新盒子", o.auth_status AS "旧盒子状态", n.auth_status AS "新盒子状态"
FROM farm.device_replacements r JOIN iot.gateways o ON o.gateway_id = r.old_gateway_id JOIN iot.gateways n ON n.gateway_id = r.new_gateway_id WHERE r.state = 'OPEN';
SELECT g.gateway_code AS "盒子", s.phase AS "停在", s.actor_id AS "谁装的", s.expires_at AS "什么时候过期"
FROM iot.gateway_onboardings s JOIN iot.gateways g USING (gateway_id) WHERE s.phase NOT IN ('READY', 'CANCELLED', 'EXPIRED');
SQL
```

第一张表三个数**都是 0 才开始退**。不是 0：

- 换新单：打开旧盒子的盒子页接着换完，或点“不换了”。已经开始搬探头的只能做完，接不下去时才会给取消。两台都报废了、页面上没有取消的，用有换盒权限的公司账号登录后台，在浏览器控制台跑（2026-12-17 本机实跑过，返回的 `state` 是 `CANCELLED` 就成了）：

  ```js
  const t = (await (await fetch('/api/iot/admin/v1/auth/session/bootstrap', { method: 'POST', credentials: 'include' })).json()).data.csrf_token
  await (await fetch('/api/iot/farm/v1/organizations/<公司编号>/device-replacements/<换新单>/cancel', { method: 'POST', credentials: 'include',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': t }, body: JSON.stringify({ client_command_id: crypto.randomUUID() }) })).json()
  ```

- 装机：让装的人打开“加盒子”接着装完，或点“取消安装”。只有本人能取消，找不到人就等它过期（开始后 24 小时）。取消或过期后先停在 `CANCEL_PENDING`，凭据服务收完尾才归零，一般几秒；一直不归零就看 `huahai-mqtt-provision` 的日志。
- 延长后还没启用的账号：等到期服务跑一轮（30 秒）。

1. 网页：`deploy.py rollback web --name device2-web --date 20261218`。
2. 再跑一次上面的查询，还都是 0，才退两个 MQTT 服务：`rm /etc/systemd/system/huahai-mqtt-{provision,expiry}.service.d/zzzzzzzz-device2-20261218.conf && systemctl daemon-reload`。
3. 后端：`deploy.py rollback backend --name device2 --date 20261218`，回到 `farm-20261217-weather-co2`。nginx 多出的行可以留着。

只退了代码的时候：

- **取下过探头的，不要更正、撤销或倒填探头登记，也不要换盒**：旧代码不认“取下”，探头会“回到”盒子上。
- **过期后续上的盒子换不了密码**：旧的凭据服务拿新的到期时间去核对密码文件，对不上。盒子本身照常连。要换密码就先把这两个服务切回新版。
- 凭据不再自动续，到期前要人工延长。
- 装在基地上的盒子，旧页面里暂时看不见，读数和气象照常；换回新代码就回来。

确实要退迁移时，先按 26.2 备份，再按 **147 → 146 → 145 → 144 → 143 → 142 → 141 → 140 → 139 → 138 → 137 → 136 → 135 → 134** 一条条退，每条前后照样核对合同：

```bash
pgdb huahai_iot < "$S/sql/baseline/next/rollback/147_box_reinstall_control_down.sql"      # 其余同样写法：<文件名>_down.sql
```

次序不能跳：后面的还在用前面的表和函数，跳着退脚本会拒绝，并写明先退哪几条（132、134、136、138、139、141 有这道检查）。**145 退不了，139 就不能退；停在这里，往前修。** 清空平台名单也不行，库里会留下 145 的触发器去读已经删掉的名单表，那家公司以后加不了探头。

回退也锁表，挑没人装设备的时候做：**143、140 锁盒子、基地、设置，收数停到它提交**；141 锁凭据两张表、145 锁单元表和设置版本表，收数等一下；139 锁账号和公司、144 锁公司，登录和收数都等一下；142、135、134 锁设备登记、校准和程序发布、接入事件；147 只锁装机会话表。

| 迁移 | 什么时候拒绝 | 退了会怎样 |
|---|---|---|
| 147 | **有取消后重装、平台还没认新轮次的盒子就拒绝**，并写明是哪一台：退了以后它一联系，下发服务就会退出。重装已装好却再没联系过的、取消收尾一直停在 `CANCEL_PENDING` 的，提示里的办法用不上：先停下查，不要删掉检查硬退。让它通电联网、装完再退；或者取消安装，等状态变成 `CANCELLED` 或 `EXPIRED`。检查脚本第 18 项是同一条查询 | 不丢数据；**退了就先不要用“重新开始”装盒子**；已经升到新轮次的盒子照常收设置；连着“当场读一次”又会隔次失败，机身编号又变回平台内部编号 |
| 146 | 有盒子刚延长、还等着重新启用账号：先让新的到期服务跑一轮 | 已续的盒子不断线；新审批恢复 30 天，不再自动续。延长后没启用、又有失败撤销的，先再撤销一次再退。提示 `WARNING …审批人账号已停用，保留…` 是正常的：为了不让那几台断线，留了一处新写法 |
| 145 | **有任何“基地气象站”单元就拒绝**，只能往前修。只要有人在“加盒子”里选过“基地气象站”就算有，没装完、后来挪走了也算；先跑下面的查询 | 没有这种单元时不丢数据；退了以后气象站盒子只能装在塘或地块 |
| 144 | 有没换完的换新单。新后端已经退了就收不掉，要先切回来：见本节“退之前先做” | 丢换新单的记录；换好的不变 |
| 143 | 不拒绝 | 丢掉全部“探头移动”权限，包括单独给个人的；“加探头”的名字改回原来的；它修好的两个老问题会回来（换盒后同盒探头读数不归塘、换来的探头重复建档） |
| 142 | **取下过任何一只探头就拒绝，只能退代码、往前修** | 没取下过时不丢数据 |
| 141 | 147、146 还在就拒绝 | 不丢数据；做过的操作照样有效 |
| 140 | 不拒绝 | 丢自动登记的记录；已经加进来源的测点留着，由人改 |
| 139 | 145、143、141、140 任何一条还在就拒绝。**平台名单或公司登记里有记录也拒绝，26.6 做过以后就是这样** | 各公司用过的型号留着；设备员又能发布型号，公司又能看到复制来的型号的证据 |
| 138 | 146、141 还在就拒绝。先确认没有别人接手、还没装完的盒子 | 不丢数据；那种盒子只能等过期或取消 |
| 137、136、135、134 | 144 还在时 136 拒绝；147、141、138 还在时 134 拒绝 | 不丢数据；改过的盒子名留着 |

退 145 之前看有没有这种单元，是 0 才退得了：

```bash
pgdb huahai_iot -Atc "SELECT count(*) FROM farm.production_units WHERE unit_type = 'STATION'"
```

139 硬要退（145、143、141、140 都已经退掉）：先 `pgdump -t iot.sensor_template_platform -t iot.sensor_model_requests` 导出，经用户同意后停掉触发器 `sensor_template_platform_guard`、清空两张表，再退。130、131 已经退不回去（22.5）。
**26.6 做过、取下过探头、或有人选过“基地气象站”之后，按“数据库不退，往前修”处理。**

## 27. 大屏地块点读数看走势（2026-12-19）

不改数据库，不动盒子和 MQTT 服务。

- 后端：塘口的历史来源、历史趋势接口放行本基地地块；新增 `GET /screens/{slug}/ponds/{地块}/weather-series`（本基地气象站某一项的走势，最长 7 天，按天读原始读数）。
- nginx 两层各两处（示例见 `deploy/farm/`）：route map 在 `history-channels` 那行后面加一行 `weather-series`；长读超时 location 的正则在 `history-channels` 后面加 `|weather-series`。先备份，`nginx -t` 通过再 reload。
- 顺序：nginx → 后端 → 网页。回退：网页 → 后端；nginx 多出的两处可以留着。

## 28. 遥感范围不再需要平台确认归属（迁移 175，2026-12-19）

基地属于所在公司：`admin_rpc.remote_monitoring_config` 一律按 `CONFIRMED` 保存（旧客户端传 `UNCONFIRMED` 也一样），并把现有 `UNCONFIRMED` 范围改为 `CONFIRMED`、修订号 +1（会按新修订重新排队取影像）。迁移前线上没有任何 `CONFIRMED` 范围，也没有塘口边界/标准记录，改修订号不丢数据。

顺序：
1. 执行 `sql/postgresql/farm/175_remote_monitoring_auto_confirm.sql`（指纹守卫：函数 md5 须为 `f0d0343c25be17567821121ebf481d44`）。
2. 后端：`deploy.py backend … --migrations-applied --l2-approved`；网页：`deploy.py web …`。
3. 核对：`SELECT remote_monitoring->>'ownership_status', count(*) FROM iot.stations GROUP BY 1` 只剩 `CONFIRMED`/空；下一轮遥感（每 5 分钟）日志出现新的 `base-…` 区域。

遥感处理器、导出入口与 IoT 主机私有副本（`/usr/local/lib/huahai-remote-sensing`）不需要改：它们本来就支持 `CONFIRMED`。

附带影响：UPDATE 会让这几个基地的版本号 +1（当时开着的编辑框保存会遇到一次版本冲突，刷新即可）；审计员账号此后也能看到各公司基地的遥感结果。迁移在已有基地塘口边界/标准记录时会中止，需人工处理。

回退（顺序不能反）：
1. 先用 `deploy.py rollback` 回退后端和网页——新后端一律提交已确认，若先回退数据库，公司账号建基地和改范围会被旧函数拒绝（403）。
2. 再执行 `sql/postgresql/farm/rollback/175_remote_monitoring_auto_confirm.sql`：恢复原函数，把 `CONFIRMED` 改回 `UNCONFIRMED`、修订号 +1。上线期间画的基地塘口边界和标准记录挂在旧修订号上，回退后会失效。

## 29. 大屏看相机照片（迁移 148，2026-12-21 已上线）

公司大屏和保险公司大屏都能点“摄像头”看地块相机照片（只读）：平台后台给每家保险公司一个“摄像头照片”总开关，授权里多一个可勾的种类“摄像头照片”（`CAMERA`，只对地块）。含迁移、涉及保险公司能看什么，属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 17 章（第 20 章也有同一份）定义的 `pgdb` / `pgdump`。
设计 `docs/plans/SCREEN_CAMERA_PHOTOS_DESIGN_20261220.md`，计划 `docs/plans/SCREEN_CAMERA_PHOTOS_PLAN_20261220.md`，本机验收 `docs/plans/SCREEN_CAMERA_PHOTOS_ACCEPTANCE_20261220.md`。

**顺序：备份 → 人工执行迁移 148 → 两层 nginx 加 6 行 → 后端 → 网页。** nginx 可以先加（旧代码遇到新路径只回 404）；后端必须在 148 之后（保险公司的读取和总开关都要 148 的函数）。

**发布脚本不会执行迁移。** `scripts/release/deploy.py` 看到 `sql/` 有变化就拒绝，直到带上 `--migrations-applied`；看到 `deploy/` 下 nginx 示例有变化，要带 `--nginx-done`；命中 L2 路径，要带 `--l2-approved`。所以必须先按 29.1 备份、人工执行 148，再按 29.3 改好两层 nginx，最后才跑脚本。每个参数都是人工确认，没做到就不能带：

```bash
F="--migrations-applied --nginx-done --l2-approved"   # 148 已在生产执行、两层 nginx 已加、用户已批准
python3 scripts/release/deploy.py check $F                              # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name screen-camera $F       # dry-run，看清改动；加 --yes 才执行
python3 scripts/release/deploy.py web --name screen-camera-web $F       # 同样先 dry-run，再加 --yes
```

**上线前建议先演练一次：** 用 29.1 的备份恢复一个临时库，依次执行 148、回退文件、再 148，三步都成功、再删掉临时库，然后才动生产。

设计稿写的是两步各自上线：第 1 步（公司大屏，3 条大屏路由和网页）不用迁移；第 2 步（保险公司）才要 148。代码已在同一分支，一次上线就按上面的顺序；用户要分两次时，第 1 次只加 29.3 的前 3 行，但后端代码里已经带着保险公司的接口，所以 148 仍要在后端之前执行。

### 29.1 迁移 148（在代码之前）

`sql/baseline/next/148_insurer_camera_access.sql`，单个事务，可重复执行：

- `farm.insurer_grants` 的种类 CHECK 加 `CAMERA`；`admin_rpc.insurer_grant_save`、`insurer_unit_matrix` 的种类清单加 `CAMERA`；
- 新表 `farm.insurer_camera_access`（总开关；没有记录 = 没开通、版本 0）和只追加的 `farm.insurer_camera_access_events`，运行账号不能直接读写；
- 新函数 `admin_rpc.insurer_camera_access_set`；`admin_rpc.insurer_json` 多带 `camera_enabled` / `camera_version`；
- 重写 `farm.insurer_visible_units`、`insurer_preview`、`insurer_display_view`：地块在有效授权里，且（总开关开着或这条授权勾了 `CAMERA`）时，这个地块的种类补上 `CAMERA`。塘一律不带。

上线时所有保险公司都是“未开通”，已有授权都不带 `CAMERA`，权限包（含“全部”）也不带，所以**迁移本身不会让任何保险公司多看到东西**。

**迁移撤不掉：回退代码不会撤销 148。** 要撤只能执行 `sql/baseline/next/rollback/148_insurer_camera_access_down.sql`（见 29.6）。

调球机的计划也想用 148 号：哪个先合进 main 用 148，后合的改号。本功能先合，球机改 149。

执行前备份：

```bash
B=/root/backups/screen-camera-$(date +%Y%m%d-%H%M%S); mkdir -p "$B"
pgdump > "$B/huahai_iot-before-148.dump"
```

执行后核对：

```bash
pgdb huahai_iot -Atc "SELECT count(*) FROM farm.insurer_camera_access"            # 0
pgdb huahai_iot -Atc "SELECT count(*) FROM farm.insurer_grants WHERE 'CAMERA' = ANY(categories)"  # 0
```

### 29.2 总开关

- 位置：平台后台 → 保险公司 → 选一家 → 头部“摄像头照片：未开通 / 已开通”和“开通 / 关闭”。
- **只有平台超级管理员能读写**（接口 `PUT /api/iot/admin/v1/insurers/{保险公司}/camera-access`，后端和数据库函数都判）。改时必须填原因（1–200 字）；别人刚改过会提示版本冲突并刷新；写审计 `insurer.camera_access.update` 和只追加的修改记录。
- 开着：这家保险公司在所有**有效授权**（没收回、在有效期内）的地块上都能看照片，不用每条授权单独勾。关着：只有勾了“摄像头照片”的授权能看。授权收回或到期，开关开着也看不到（接口一律 404）。
- 一家保险公司的开关不影响别家。
- 保险公司看不到相机地址、型号和盒子编号，只看视角名、相机编号、拍照时间和照片。

开不开、给哪家开是业务决定，上线后由用户逐家定，不要顺手打开。

### 29.3 nginx 三个 map

**线上只加下面 6 行，不要拿示例整份覆盖线上文件。** 各自备份原文件，`nginx -t` 通过再 reload。`scripts/patch_sensor_nginx_routes.py` 不会带上这些行。

公司大屏读照片，加进两层 `nginx-farm-route-map` 的 `$huahai_farm_admin_route_allowed`（**边缘与 IoT 两层都加**，3 行，示例在 `deploy/farm/nginx-farm-route-map.conf.example`）：

```nginx
    "~^GET:/api/iot/admin/v1/screens/[A-Za-z0-9_-]+/ponds/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/cameras$" 1;
    "~^GET:/api/iot/admin/v1/screens/[A-Za-z0-9_-]+/ponds/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/cameras/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/photos$" 1;
    "~^GET:/api/iot/admin/v1/screens/[A-Za-z0-9_-]+/ponds/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/camera-assets/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$" 1;
```

保险公司读视角和历史照片，加进两层 `nginx-farm-route-map` 的**第一个** map `$huahai_farm_route_allowed`（**两层都加**，2 行；放进 `$huahai_farm_admin_route_allowed` 仍是 404）。保险公司取图片走已有的 `media/{附件}/access` 和下载路由，不另加：

```nginx
    "~^GET:/api/iot/farm/v1/insurer/units/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/cameras$" 1;
    "~^GET:/api/iot/farm/v1/insurer/units/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/cameras/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/photos$" 1;
```

总开关，加进 `$huahai_admin_route_allowed`（**边缘与 IoT 两台都加**，1 行，示例在 `deploy/nginx-admin-route-map.conf.example`）：

```nginx
    "~^PUT:/api/iot/admin/v1/insurers/[A-Za-z0-9_.:-]{1,128}/camera-access$" 1;
```

发完后端再核对，不登录访问，GET 应是 401，PUT 是 401 或 403，**404 说明漏了一层或放错了 map**：

```bash
U=00000000-0000-4000-8000-000000000000
for p in admin/v1/screens/x/ponds/$U/cameras admin/v1/screens/x/ponds/$U/cameras/$U/photos admin/v1/screens/x/ponds/$U/camera-assets/$U \
         farm/v1/insurer/units/$U/cameras farm/v1/insurer/units/$U/cameras/$U/photos; do
  curl -s -o /dev/null -w "%{http_code} $p\n" "https://<后台域名>/api/iot/$p"; done
curl -s -o /dev/null -w '%{http_code} camera-access\n' -X PUT "https://<后台域名>/api/iot/admin/v1/insurers/$U/camera-access"
```

### 29.4 上线前查 CSP（只读）

两个大屏都先把照片取成浏览器里的临时地址（`blob:`）再显示，所以正式后台网页那份 nginx 的 `Content-Security-Policy` 里 `img-src` **必须含 `blob:`**，否则照片位置一直是空的或“照片暂时无法查看”。

仓库里两份示例不一样：`deploy/farm/nginx-admin-edge-farm-vhost.conf.example` 第 29 行有 `blob:`，`deploy/nginx-admin-edge-vhost.conf.example` 第 24 行没有。**以服务器上实际在用的那份为准**，上线前在边缘机上看：

```bash
nginx -T 2>/dev/null | grep -n 'Content-Security-Policy'
```

后台域名那一条的 `img-src` 里要有 `blob:`。基地页的相机照片同样用 `blob:`：线上基地页如果能正常看到相机照片，说明在用的那份已经带了；仍要核对一遍。没有就在那一条的 `img-src` 后面加 ` blob:`，备份、`nginx -t`、reload，算一次 nginx 改动，要用户同意。

### 29.5 上线后核对

1. 有相机的公司大屏：底部按钮行有“摄像头”，点开能看照片墙、点一张看历史、“返回”回到照片墙；只有塘的基地没有这个按钮。
2. 平台后台用“预览大屏”（`/screens/insurer?as_insurer=<保险公司编号>`）看一家已授权地块的保险公司：总开关没开、授权没勾时没有“摄像头”按钮。真要给某家开时再按 29.2 操作，开完用预览确认能看到。
3. 后端日志没有 `insurer_camera_access` 相关的报错。

### 29.6 回退

1. 先 `scripts/release/deploy.py rollback` 退网页和后端。nginx 多出的 6 行可以留着。
2. 要撤数据库时再执行 `sql/baseline/next/rollback/148_insurer_camera_access_down.sql`（单个事务，可重复执行）：先把各授权里的 `CAMERA` 去掉（不改授权版本号），再改回 CHECK，删掉总开关和修改记录两张表，恢复 6 个函数在 148 之前的定义。**总开关状态和修改记录会随表删掉**（审计日志 `iot.audit_logs` 保留），之后要重新开就得重新一家家开。之后有更晚的函数引用这两张表时脚本会拒绝，先退那些。

已知：`sql/ops/delete_insurer_test_data.sql` 还不会删这两张新表。开过总开关的测试保险公司用它删会被外键挡住，要先删 `farm.insurer_camera_access_events`、`farm.insurer_camera_access` 里这家的行（只追加的修改记录要不要删，删之前问用户）。

## 30. 后台调果园球机（迁移 149，2026-12-21 已上线）

**2026-12-21 已按本章上线**（PR #42，main `bf67c842`）：迁移 149、两层 nginx、后端和网页；下发服务 `huahai-config-dispatch` 12-21 已按 30.2 第 1–4 步手工换到本次发布目录，开关 `HUAI_CAMERA_PTZ_ENABLED` 关着；盒子程序 2.4.0-ed2 和打开开关见第 31 章。

有权登记相机的人在基地页的摄像头里点“调整”，能让球机转到某个预置位、上下左右挪一步、拉近拉远，看预览图，满意了“存为预置位”。存好后视角加一个版本，照片历史里在新版本第一张前标“方向调整”。含迁移、新的设备指令和数据库授权，属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 17 章（第 20 章也有同一份）定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。
设计 `docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_DESIGN_20261220.md`，计划 `docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_PLAN_20261220.md`，本机验收 `docs/plans/ORCHARD_CAMERA_PTZ_ADJUST_ACCEPTANCE_20261220.md`。

**前提：148 已在生产执行。** 第 29 章（大屏看相机照片，迁移 148）2026-12-21 已上线，149 排在它后面。149 自己的前置检查只查 120、121、132、147，**不查 148**，所以执行前按 30.1 第 2 步确认一次。

**顺序：取文件 → 备份 → 临时库演练 → 人工执行 149 → 两层 nginx 加农事 2 条、设备入口 2 个 → 后端（农事接口和收图服务）→ 网页 → 下发服务换到新代码、开开关。** 这些都做完，**盒子程序没换之前仍然调不了**：现在的盒子程序不认 `CAMERA_PTZ` 指令，hello 里也不报 `camera_ptz_v1`，后台球机视角旁的“调整”是灰的，旁边写“盒子程序还不支持调整”，不会下发。盒子程序要在白名单 `ALLOWED_KINDS` 加 `CAMERA_PTZ`、hello 声明 `camera_ptz_v1`，另有盒子计划，发布见第 31 章，远程装新程序要用户另外批准。

**发布脚本不会执行迁移**，参数照第 29 章：149 已在生产执行才能带 `--migrations-applied`，30.3 的 nginx 两层都加好才能带 `--nginx-done`，用户批准才能带 `--l2-approved`。

```bash
F="--migrations-applied --nginx-done --l2-approved"
python3 scripts/release/deploy.py check $F                          # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name camera-ptz $F      # dry-run，看清改动；加 --yes 才执行
python3 scripts/release/deploy.py web --name camera-ptz-web $F      # 同样先 dry-run，再加 --yes
```

### 30.1 迁移 149（在代码之前）

`sql/baseline/next/149_camera_ptz_adjust.sql`，单个事务，可重复执行。依赖 120、121、132、147（缺哪个会拒绝并写明），以及已执行的 148（它不检查，见上）。

- 新表 `farm.camera_ptz_commands`（一条指令一行，只增不删，本身就是审计记录）和 `farm.camera_ptz_previews`（预览图，同时是它的上传单），都强制行级安全；
- 已有表上新增两条行级安全策略：`farm.cameras` 的 `ptz_dispatch_read`（下发账号属主读相机编号、核对盒子），`iot.sensor_control_hello_events` 的 `farm_ptz_capability_read`（判断盒子程序支不支持调整）；
- `farm.camera_views` 加 5 个可空列（`ptz_` 开头），只有存预置位时插的新版本才写；
- 文件用途 CHECK 加 `CAMERA_PREVIEW`，原有值不变；
- 判断盒子能不能调、下发和收结果、收预览图、清理 7 天前预览图的函数，分别授权给运行账号、下发账号、收图账号；
- `iot.sensor_control_hello_events` 加索引 `sensor_control_hello_events_gateway_received_idx`（按盒子、新的在前）。这张表只增不清，2026-12-21 线上约 14.7 万行、127 MB；建索引一两秒，期间盒子 hello 写入会等一下，超过 30 秒整个迁移回滚；
- 执行前检查 `huahai_owner` 是超级用户或带 BYPASSRLS（同 131），不是就拒绝；
- 不改任何已有函数，不改历史契约登记的对象（契约只核对函数、触发器和登记表的权限，不核对索引）。

**第 1 步：取文件。** 本机仓库从发布提交取出迁移和回退两个文件，传到主机：

```bash
# 本机仓库
git archive --format=tar <发布提交> sql/baseline/next/149_camera_ptz_adjust.sql \
  sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql > camera-ptz-<日期>.tar
# 传到物联网主机后（root）
S=/data/import/camera-ptz-<日期>; install -d -m 0700 "$S" && tar -xf camera-ptz-<日期>.tar -C "$S" \
  && sha256sum "$S"/sql/baseline/next/149_camera_ptz_adjust.sql "$S"/sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql
```

两个摘要和本机算的对一遍，不一样就停。本机（macOS 用 `shasum -a 256`，Linux 用 `sha256sum`）：

```bash
for f in sql/baseline/next/149_camera_ptz_adjust.sql sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql; do
  git show <发布提交>:"$f" | shasum -a 256; done
```

**第 2 步：确认 148 已执行，备份，记契约。**

```bash
pgdb huahai_iot -Atc "SELECT to_regclass('farm.insurer_camera_access') IS NOT NULL"      # t；是 f 说明 148 没执行，停
pgdb huahai_iot -Atc "SELECT to_regclass('farm.camera_ptz_commands') IS NULL"           # t；是 f 说明 149 已经执行过，先查清
B=/data/backups/huahai-camera-ptz-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-149.dump" \
  && pgtoc < "$B/huahai_iot-before-149.dump" > "$B/huahai_iot-before-149.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-149.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 第一列必须是 t，记下第二列
```

把备份完整路径记进部署记录。

**第 3 步：临时库演练**（照 26.2：恢复时**不加** `--no-owner --no-acl`，否则契约一定是 `f`）。先照 26.2 确认 `huahai_iot_restore_test` 不存在或没人连着，再：

```bash
droptest() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" dropdb -U huahai_owner huahai_iot_restore_test'; }
created=; docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" createdb -U huahai_owner huahai_iot_restore_test' && created=1
[ -n "$created" ] && ( docker exec -i "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore --exit-on-error -U huahai_owner -d huahai_iot_restore_test' \
    < "$B/huahai_iot-before-149.dump" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/149_camera_ptz_adjust.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/149_camera_ptz_adjust.sql" || exit 1          # 可重复执行
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/149_camera_ptz_adjust.sql" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
) && echo 演练全部通过
[ -n "$created" ] && droptest      # 只删这次自己建的临时库（里面是整份线上数据）；建库失败说明库已存在，不碰它
```

没有打印“演练全部通过”就停，回报，不要往下执行生产。打印出的两次契约必须都是 `t`、指纹相同，并和第 2 步记下的一样。

**第 4 步：用户同意后在生产执行**（单独粘贴这一段；`pgdb` 自带 `ON_ERROR_STOP=1` 和 `lock_timeout=5s`，149 文件里也设了 `lock_timeout 5s`、`statement_timeout 30s`）：

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/149_camera_ptz_adjust.sql" || exit 1 ) && echo 生产执行完成
```

没有打印“生产执行完成”就停。锁等不到会整体回滚，什么都没改，挑没人操作的时候再执行一次。

执行后核对：

```bash
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和第 2 步完全相同
pgdb huahai_iot -Atc "SELECT count(*) FROM farm.camera_ptz_commands"                       # 0
pgdb huahai_iot -Atc "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='media_assets_upload_purpose_check'" | grep -c CAMERA_PREVIEW   # 1
```

**回退代码不会撤销 149**，要撤见 30.6。

### 30.2 下发开关 `HUAI_CAMERA_PTZ_ENABLED`

- 在下发服务 `huahai-config-dispatch` 的环境文件 `/etc/huahai-sensor-config/control.env`（示例 `deploy/sensor-config/control.env.example`，已写 `HUAI_CAMERA_PTZ_ENABLED=false`）。**默认关**：不写或写 `false` 时，下发服务不发调球机指令，也不处理盒子的调球机回报（收到就丢掉）。
- 开关关着、盒子又已经装了新程序时，后台照样能下指令，但不会发到盒子，面板等到超时报失败。盒子都没装新程序时，“调整”是灰的，开不开没有区别。所以开关要在盒子程序到位之前开好。
- 盒子回报走已有的 `/diagnostic` 主题（试采、改地址也用它），不加新的 MQTT 主题。开之前核对控制服务能订阅、设备能发布这个主题（`deploy/sensor-config/README.md`）。
- 开不开、什么时候开，由用户决定。

**发布脚本不换 `huahai-config-dispatch`**（见 26.5 的表，它在 `farm-20261215-ed2`）。旧代码不认识调球机，开关对它无效。要开，得手工把它换到这次的 release 目录。**这会把 12-15 以来它用到的所有改动一起带上线**：这个进程不只管调球机，还管盒子上线登记（hello）、配置下发、试采、改地址、凭据迁移、程序发布，所以照 22.3 第 1 步先核对：

1. 列出两个 release 之间它会用到的文件差异，确认没有带上没打算上线的改动：

   ```bash
   OLD=$(systemctl show -p WorkingDirectory --value huahai-config-dispatch)      # 应是 farm-20261215-ed2 的目录
   R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin); cat "$OLD/RELEASE-SHA.txt" "$R/RELEASE-SHA.txt"
   cd "$R" && for f in src/huahai_iot/config_control_service.py src/huahai_iot/config_control.py src/huahai_iot/config_dispatch.py \
       src/huahai_iot/app_release.py src/huahai_iot/mqtt_ingest.py src/huahai_iot/mqtt_payload_adapter.py src/huahai_iot/runtime.py \
       src/huahai_iot/config.py src/huahai_iot/sensor_address_service.py src/huahai_iot/sensor_diagnostic_service.py \
       src/huahai_iot/gateway_onboarding_service.py src/huahai_iot/credential_migration.py \
       src/huahai_iot/camera_ptz_control.py src/huahai_iot/camera_ptz_service.py \
       src/huahai_iot_admin/app_release_repository.py src/huahai_iot_admin/camera_ptz_repository.py \
       src/huahai_iot_admin/config_dispatch_repository.py src/huahai_iot_admin/metadata_repository.py \
       src/huahai_iot_admin/sensor_address_repository.py src/huahai_iot_admin/sensor_diagnostic_repository.py \
       src/huahai_iot_admin/sensor_report_repository.py; do
     cmp -s "$OLD/$f" "$f" || echo "有变化：$f"; done
   ```

   这份清单是 `config_control_service.py` 顶部直接导入的模块，加上开关打开时才导入的两个（装机、凭据迁移）。有变化的文件逐个 `diff -u "$OLD/$f" "$R/$f"` 看，或在本机仓库用 `git diff <旧提交> <新提交> -- <文件>`，确认每处改动都已上线过或这次打算上线；这些文件再导入的模块也要看一眼。看不清的先停，回报。
2. 用它自己的账号和运行环境试导入新代码：

   ```bash
   systemctl cat huahai-config-dispatch.service                     # 先看线上实际写法、运行环境和已有 drop-in
   runuser -u huahai-config-control -- env PYTHONPATH="$R/src" <它的 python> -B \
     -c 'import huahai_iot.config_control_service, huahai_iot.camera_ptz_service; print("能导入")'   # 报错就停
   ```

3. **先换代码，开关关着**：照 26.5 给 `huahai-mqtt-provision` 加 drop-in 的做法，新加一份 drop-in（名字排在已有文件后面，旧的留着做备份），把 `WorkingDirectory` 和 `PYTHONPATH` 换到 `$R`；环境文件里有 `PYTHONPATH` 时改那个文件。`control.env` 先**不加**开关（或写 `HUAI_CAMERA_PTZ_ENABLED=false`），然后 `systemctl daemon-reload && systemctl restart huahai-config-dispatch`。重启期间正在进行的配置下发、试采、改地址会中断一下，挑没人操作的时候。
4. 看日志 `journalctl -u huahai-config-dispatch --since '-5 min' --no-pager`，没有 Traceback；用一台在用的盒子发一次设置，确认配置下发照常。有问题就删掉第 3 步的 drop-in 退回旧代码，不往下做。
5. **再开开关**（用户同意开的时候）：`control.env` 改成 `HUAI_CAMERA_PTZ_ENABLED=true`（改前留 `.bak`），`systemctl restart huahai-config-dispatch`，照第 4 步再看一次日志和配置下发。这样新代码的问题和开关的问题分得开。

- **`$R` 这个 release 目录以后不能删**：下发服务一直用它。
- **以后的发布也不会带它**（同 26.5 对两个 MQTT 服务的说明），再改它用到的代码时要照这里再手工换一次。

### 30.3 nginx 两层

**只加下面这些，不要拿示例整份覆盖线上文件。** 每层改前备份，`nginx -t` 通过再 reload；先中继、后边缘。旧代码遇到新路径只回 404，先加没有影响。

农事 2 条（下指令、查结果），加进**边缘和中继两层** `nginx-farm-route-map` 的第一个 map `$huahai_farm_route_allowed`，示例 `deploy/farm/nginx-farm-route-map.conf.example` 里“调球机：下指令、查结果”下面两行：

```nginx
    "~^POST:/api/iot/farm/v1/organizations/<UUID>/units/<UUID>/camera-ptz$" 1;
    "~^GET:/api/iot/farm/v1/organizations/<UUID>/units/<UUID>/camera-ptz/<UUID>$" 1;
```

（`<UUID>` 照示例写全：`[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}`。预览图走已有的 `media/{附件}/access` 和下载路由，不另加。）

盒子传预览图的 2 个设备入口，加进两层 vhost，和第 25 章的三个收图 `location` 放在一起、`location /api/iot/control/ { return 404; }` 之前。照抄示例里 `camera-previews` 的两段（写法和 `camera-uploads` 一样，只换了路径）：

| 层 | 示例 | 转到 |
|---|---|---|
| 中继 | `deploy/farm/nginx-admin-relay-farm-vhost.conf.example` | `127.0.0.1:8097` |
| 边缘 | `deploy/farm/nginx-admin-edge-farm-vhost.conf.example`（`<中继内网IP>` 换成现网值） | 中继 `18081` |

| 路径（节点名之后） | 方法 | 请求体上限 |
|---|---|---|
| `/camera-previews` | POST | 64k |
| `/camera-previews/{上传单}/content` | PUT | 4m（不缓存请求体，读写超时 120 秒） |

发完后端再核对，**404 说明漏了一层或放错了地方**：

```bash
U=00000000-0000-4000-8000-000000000000
curl -s -o /dev/null -w '%{http_code} 下指令\n' -X POST "https://<后台域名>/api/iot/farm/v1/organizations/$U/units/$U/camera-ptz"   # 401；403 也算通（同 26.4）
curl -s -o /dev/null -w '%{http_code} 查结果\n' "https://<后台域名>/api/iot/farm/v1/organizations/$U/units/$U/camera-ptz/$U"           # 401
D=https://<后台域名>/api/iot/control/v1/devices/test-node-01
curl -s -w ' %{http_code}\n' -X POST "$D/camera-previews"                 # 401 或 403，带 reason_code
curl -s -w ' %{http_code}\n' -X PUT "$D/camera-previews/$U/content"       # 401 或 403，带 reason_code
```

### 30.4 上线后核对

1. 收图服务日志没有 `camera preview purge failed`（它每小时清一次存满 7 天的预览图）。被别的表引用、清不掉的那张会跳过，数据库日志里记 `HUAI_CAMERA_PREVIEW_PURGE_SKIPPED`，不影响其余的。
2. 有球机的基地页打开摄像头：球机的视角旁有“调整”；盒子程序没换时按钮是灰的，旁边写“盒子程序还不支持调整”，盒子离线写“盒子离线”。枪机的视角没有“调整”。
3. 保险公司账号看不到“调整”，拿预览图编号请求下载是 404。
4. 盒子程序到位、开关开着之后，再按验收记录走一遍真球机：调整、看预览、存预置位、照片历史出现“方向调整”。

### 30.5 预览图和磁盘

预览图和照片放在同一个目录（`/data/huahai-camera/photos`），每张不超过 3 MB，存满 7 天连行带文件删掉。调一次大约几张到十几张，占地很小。预览图不进照片墙、AI 和存证。数据库备份里有预览行和资产行，**预览图文件不在数据库备份里**（和照片文件一样在这个目录）。

### 30.6 回退

新开的 shell 先照第 17 章重新定义 `PGC`、`pgdb` / `pgdump` / `pgtoc`，再设 `S=/data/import/camera-ptz-<日期>`（30.1 第 1 步的目录）；目录已经不在了就照 30.1 第 1 步重新取文件、对摘要。

1. 关开关：`control.env` 去掉 `HUAI_CAMERA_PTZ_ENABLED` 或改成 `false`，重启 `huahai-config-dispatch`。要连代码一起退回时，删掉 30.2 第 3 步加的 drop-in，`systemctl daemon-reload && systemctl restart huahai-config-dispatch`，它回到 `farm-20261215-ed2`。
2. `scripts/release/deploy.py rollback` 退网页和后端。nginx 多出的 4 条可以留着（没有代码接，回 404）。
3. 要撤数据库时，代码必须已经退回、下发服务已关开关或退回。**只要有人真的调过一次，回退脚本就会拒绝**：指令表或预览图表里有任何行、或还有 `CAMERA_PREVIEW` 文件。指令行是审计记录，存过预置位的还加了视角版本，不为回退去删这些数据；这时停在第 2 步就行，新表留着无害。先看能不能退、记契约、备份：

   ```bash
   pgdb huahai_iot -At <<'SQL'
   SELECT (SELECT count(*) FROM farm.camera_ptz_commands), (SELECT count(*) FROM farm.camera_ptz_previews),
          (SELECT count(*) FROM farm.media_assets WHERE upload_purpose = 'CAMERA_PREVIEW');
   SELECT farm._history_contract_ok(), farm._history_contract_hash();
   SQL
   ```

   第一行三个数都是 0 才往下做；记下第二行。照 30.1 第 2 步再备份一次（文件名换成 `before-149-down`），然后：

   ```bash
   ( pgdb huahai_iot < "$S/sql/baseline/next/rollback/149_camera_ptz_adjust_down.sql" || exit 1 ) && echo 回退执行完成
   pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和上面记下的完全相同
   pgdb huahai_iot -Atc "SELECT to_regclass('farm.camera_ptz_commands') IS NULL"           # t
   ```

   回退脚本是单个事务、可重复执行，执行账号要能绕过行级安全（`huahai_owner` 可以，见第 25 章）；被拒绝时什么都没删。没有打印“回退执行完成”就停。

## 31. 盒子程序 2.4.0-ed2：调球机、每 10 分钟取拍照计划、hello 带 WiFi 名称（未发布）

ED2 盒子认平台的调球机指令（`CAMERA_PTZ`）：转到预置位、挪一步、存预置位、结束，拍预览图上传，回报结果，hello 里声明 `capabilities.camera_ptz_v1`，后台基地页摄像头里的“调整”才能用。同一版顺带：盒子每 10 分钟取一次拍照计划（原 6 小时）；hello 带 `capabilities.wifi_ssid_hex`（盒子现在连的 WiFi 名称的 UTF-8 hex，只名称、不带密码，第 32 章的盒子页显示它）。远程给盒子装程序、打开下发开关都要**用户当次批准**。
计划 `docs/plans/ORCHARD_CAMERA_PTZ_BOX_PLAN_20261221.md`，本机验收 `docs/plans/ORCHARD_CAMERA_PTZ_BOX_ACCEPTANCE_20261221.md`；平台部分见第 30 章（2026-12-21 已上线）。

**前提：** 第 30 章已上线（迁移 149、nginx、后端、网页）；下发服务 `huahai-config-dispatch` 已按 30.2 第 1–4 步换到新代码（第 30 章，12-21），开关关着。这一章**不改数据库、不改 nginx、不改平台代码**。

**体积（候选包，常量还没实测时量的，见验收记录）：** ED2 整包 203,468 字节（上限 262,144）；`application.py` 压缩后 54,946（单文件上限 65,536，余 10,590）。**ED1 整包 130,865，上限 131,072，只余 207 字节**：`application.py`、`control_runtime.py` 两个型号共用，ED1 包也带它们，以后再改这两个文件，要先在别处腾出地方，否则 ED1 打不了包（`tests/test_ed1_v2_bundle.py` 会报出余量）。

### 31.1 失败码

盒子回报 `FAILED` 时的 `error_code`（计划“我替你定的”第 8 条，外加盒子自己出错的一个）：

| 码 | 什么时候 | 后台面板显示 |
|---|---|---|
| `CAMERA_UNREACHABLE` | 连不上球机、超时，网口打不开 | 连不上球机，请检查网线和电源 |
| `CAMERA_AUTH_FAILED` | 球机认证失败或已锁（不重试，防锁号） | 球机用户名或密码不对，请在盒子上重新设置 |
| `PTZ_REJECTED` | 球机回 400、位置读不懂 | 球机没有执行这一步 |
| `SNAPSHOT_FAILED` | 转好了没拍成预览（带位置），预览超过 512 KB 也算 | 球机转好了，但预览图没拍成 |
| `UNKNOWN_CAMERA` | 盒子的相机清单里没有这个编号的球机 | 盒子上没有这台相机，请刷新 |
| `RELAY_POWERED` | 球机走继电器供电 | 这台球机平时断电，暂不能在后台调整 |
| `BUSY_ROUND` | 正在整点拍照、到点的轮次在等、或上一条调球机任务还没做完（含预览还在传） | 正在整点拍照，过几分钟再试 |
| `CAMERA_INTERNAL_ERROR` | 盒子内部出错：时钟/纪元不对、意外异常等 | 后台没有单独文字，按认不出的码显示“球机没有执行这一步” |

后台认不出的码一律显示“球机没有执行这一步”（`admin-web/src/fieldCameras/api.ts` 的 `ptzFailText`），不会把原始码露给用户；要看原码查 `farm.camera_ptz_commands` 的 `error_code`。给 `CAMERA_INTERNAL_ERROR` 加单独文字记在验收记录的后续事项里，这一章不改平台。

### 31.2 发布步骤

1. **从含实测换算的 main 重打包。** 球机的单位 2026-12-31 已在现场实测，`firmware/ed1_v2/camera_ptz.py` 的换算已照结果改（数据见 `docs/plans/ORCHARD_CAMERA_PTZ_BOX_ACCEPTANCE_20261221.md` 第 3 节）；在这之前打的包不能用。合并进 main 后重新打包（输出目录必须是新的，不进 git）：

   ```bash
   uv run python scripts/build_ed1_v2_bundle.py <候选目录> --version 2.4.0-ed2 --target-hardware ED2-V1 --vendor-firmware 0.1.1 --config-template config.v2.example.py
   ```

   记下打印的 `MANIFEST_SHA256` 和 `TOTAL_SIZE`。本章“体积”一段是改换算前量的，改后 `camera_ptz.py` 略小。

2. **登记前先在真 ED2 上跑过这一版**（照 22.4：登记后数据库退不回去，模拟盒子和自动测试不能代替）。用现场那台 ED2，用户在场，盒子上在用的 2.3.0-ed2 不动：
   1. Thonny 连上盒子，在盒子根目录建一个单独的文件夹 `/try240`，把候选目录 `apps/candidate/` 下的全部文件拷进去（不拷进 `/ed1/apps/` 下的任何程序槽）。
   2. Thonny 点“停止/重启后端”（软复位，同 Ctrl+D），提示符出来前按 Ctrl+C 打断正在跑的程序，回到 `>>>`。
   3. 在 Shell 里粘贴下面一段，按依赖顺序导入（先把软复位后已加载的旧槽模块清掉，否则 `import` 会直接拿到旧的那份）。名单就是候选目录里的 15 个文件（`scripts/build_ed1_v2_bundle.py` 的 `PACKAGE_FILES` 加 ED2 的 `MODEL_FILES`）；`app_slots` 在根目录、不随远程升级更新，照常从根目录取，不在名单里：

      ```python
      import sys
      import gc
      NAMES = ("template_codec", "control_runtime", "network_runtime", "camera_dahua",
               "camera_uplink", "camera_store", "camera_hw", "camera_worker", "camera_ptz",
               "mqtt_outbox", "segment_outbox", "board_ed2", "scheduler", "multi_bus", "application")
      for n in NAMES:
          sys.modules.pop(n, None)
      sys.path.insert(0, "/try240")
      gc.collect()
      for n in NAMES:
          m = __import__(n)
          print(n, m.__file__)
      p = sys.modules["camera_ptz"]
      print("PTZ", p.TILT_MIN, p.TILT_MAX, p.ZOOM_MAX, p.PAN_SIGN, p.TILT_SIGN, p.to_device(0, 0, 2.2))
      ```

      通过的标准：每一行都打印出来、没有 Traceback，**每个 `__file__` 都以 `/try240/` 开头**（有一个不是，说明拿到的是程序槽里的旧文件，这次不算），最后一行是 `PTZ -15 90 25 1 -1 (0, 0, 8)`。
   4. 在 Shell 里执行 `import machine; machine.reset()`（或断电重启），**这次不按 Ctrl+C**，让盒子照常启动。不要只点“停止/重启后端”：Thonny 的软复位可能停在提示符、不跑 `main.py`。在 Shell 里或平台上确认回到 2.3.0-ed2：`pgdb huahai_iot -Atc "SELECT received_at, capabilities->>'app_version' FROM iot.sensor_control_hello_events WHERE node_id = '<盒子节点名>' ORDER BY received_at DESC LIMIT 1"` 时间在软复位之后、版本是 `2.3.0-ed2`；后台盒子页探头读数在 10 分钟内继续更新。
   5. 核对完删掉 `/try240`（Thonny 文件面板右键删除），免得以后误用。

   任何一步不通过就不登记，回报。

3. **登记**（命令见 `deploy/sensor-config/README.md`“按型号打包和登记”，用新 release 的代码运行）：
   1. `prepare_sensor_app_artifact.py --bundle <候选目录> --review-evidence <审核记录> --output <私有目录>`；审核记录照实写，不把模拟写成实物验收；
   2. `register_sensor_app_release.py register` 先不带 `--apply` 预检，核对版本 `2.4.0-ed2`、型号 `ED2-V1`、大小和指纹，再带 `--apply --confirm "<预检给出的确认文字>"`；
   3. `register_gateway_install_bundle.py` 先预检，记下 `INSTALL_SHA256`，再带 `--apply --reviewed-install-sha256 … --review-evidence-sha256 …` 登记。ED2 出厂没有 `main.py`，不加 `--factory-main-sha256`。

4. **经平台给现场盒子装 2.4.0-ed2**（**要用户当次批准**）：后台 设备 › 盒子页 › “升级程序”，看到 `2.3.0-ed2 → 2.4.0-ed2`，点“开始升级”。盒子自己下载、换到另一个程序槽试运行，试运行不过会自动退回 2.3.0-ed2。装好后看最新一条 hello：

   ```bash
   pgdb huahai_iot -Atc "SELECT received_at, capabilities->>'app_version', capabilities->'camera_ptz_v1', capabilities ? 'wifi_ssid_hex'
     FROM iot.sensor_control_hello_events WHERE node_id = '<盒子节点名>' ORDER BY received_at DESC LIMIT 1"
   # 期望：2.4.0-ed2 | true | t（4G 盒子或没配 WiFi 时第四列是 f）
   ```

   `camera_ptz_v1` 只在盒子上有相机设置文件（`/camera_settings.json`）时才写。装好后后台球机视角旁的“调整”不再是灰的（开关没开时点了会等到超时报失败，所以第 5 步紧跟着做）。

5. **打开下发开关**（**要用户当次批准**）：先确认下发服务跑的是 149 或更新的发布：

   ```bash
   cat "$(systemctl show -p WorkingDirectory --value huahai-config-dispatch)/RELEASE-SHA.txt"   # 物联网主机：下发服务的提交号
   git merge-base --is-ancestor bf67c842 <上面的提交号> && echo 含149                           # 本机仓库：bf67c842 是第 30 章上线的 main
   ```

   没打印“含149”（或目录还是 `farm-20261215-ed2`）就停，回报，不开开关。核对通过后照 30.2 第 5 步：`/etc/huahai-sensor-config/control.env` 改成 `HUAI_CAMERA_PTZ_ENABLED=true`（改前留 `.bak`），`systemctl restart huahai-config-dispatch`，`journalctl -u huahai-config-dispatch --since '-5 min' --no-pager` 没有 Traceback，再发一次设置确认配置下发照常。

6. **现场验收**（用户在后台点，我看日志和数据库；结果补进验收记录）：
   - 三个预置位各调一次：打开“调整”面板 → 左、右、上、下、拉近、拉远各一步 → “存为预置位”；照片历史里新版本第一张前出现“方向调整”；
   - 量“按一次到看见预览”的秒数（转动后要等 `preset_wait_s`，再读位置、抓图、回报、传预览）；
   - 左右方向对不对：点“左”画面应往左转；反了就改 `PAN_SIGN`（上下反了改 `TILT_SIGN`），回到第 1 步重新提交、打包、登记、发版（版本号往上加）；
   - 调整期间看探头读数间隔有没有拉长；下一轮整点照片是新方向；
   - **结果 OK 后预览还在传时，盒子对下一条指令回 `BUSY_ROUND`**（面板显示“正在整点拍照，过几分钟再试”），最长约 2 分钟：操作的人等预览出来再点下一步，不是故障；
   - 盒子页“设置 › WiFi”显示 WiFi 名称（要第 32 章也已上线）；拍照计划改了以后 10 分钟内盒子按新钟点拍。

7. **回退**：
   1. 关开关：`control.env` 去掉 `HUAI_CAMERA_PTZ_ENABLED` 或改成 `false`，重启 `huahai-config-dispatch`（30.6 第 1 步）。
   2. 经平台把盒子装回 2.3.0-ed2：盒子页“升级程序”里点“退回到 2.3.0-ed2”。**平台只能退一级**（退到这台盒子的上一版）：如果第 6 步已经为改方向发过更高的版本（比如 2.4.1-ed2），点“退回”只会到 2.4.0-ed2，再点一次又回到 2.4.1-ed2，到不了 2.3.0-ed2。这时要回旧程序，只能用 2.3.0-ed2 的代码重新打包（版本号比已登记的都大，例如 2.4.2-ed2），照第 1–4 步登记并升级。旧程序能读新程序写的指令序号记录（调球机指令写序号时 kind 记成 `DIAGNOSTIC_READ`，计划“我替你定的”第 1 条），退回后开机不会报 `CONTROL_SEQUENCE_STATE_INVALID`。退回后 hello 不再有 `camera_ptz_v1`，“调整”变灰；盒子又变回每 6 小时取一次拍照计划，盒子页的 WiFi 名称也没了。
   3. 已登记的 2.4.0-ed2 不删（登记记录退不回去，见 22.5），**它仍是 ED2 的“最新版”**：后台“升级程序”对每台 ED2 盒子还会显示 `→ 2.4.0-ed2`，新装的 ED2 也会装它。登记脚本没有取消“最新”的办法（“最新”就是最后登记的那一版），所以修好前告诉操作的人**不要点“开始升级”**、先不装新 ED2；修好后发更高的版本号，它就成了新的“最新版”。

## 32. 果园摄像头 4 处小改（迁移 150，2026-12-21 已上线）

拍照钟点不再限每天 12 轮（0–23 点随便选）；盒子报了失败马上显示“没拍到”，有新照片就不算掉线；大屏“摄像头”按钮挪到第 2 个；盒子页“设置 › WiFi”显示盒子现在连的 WiFi 名称（只名称，平台不存密码）。含迁移，属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 17 章（第 20 章也有同一份）定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。
计划 `docs/plans/ORCHARD_CAMERA_SMALL_FIXES_PLAN_20261221.md`（无独立设计稿，用户 12-21 的四条决定写在计划开头）。

**前提：149 已在生产执行。** 150 依赖 149 给 `iot.sensor_control_hello_events` 的三列读授权、只读策略 `farm_ptz_capability_read` 和索引 `sensor_control_hello_events_gateway_received_idx`；149 没执行时 150 会拒绝并写明。149 已于 2026-12-21 在生产执行（第 30 章）；执行 150 前仍先核对 149 确实在库里（例如 `pgdb huahai_iot -Atc "SELECT to_regclass('iot.sensor_control_hello_events_gateway_received_idx') IS NOT NULL"` 为 t），不在就先按第 30 章做完 30.1 再来。

**顺序：取文件 → 备份 → 临时库演练 → 人工执行 150 → 后端（只有农事接口：`camera_registry`、`camera_section`、`device_detail`）→ 网页。** 和第 30 章不同：

- **不改 nginx**：没有新路径，盒子页、拍照计划、照片墙都走已有的路由；
- **不换下发服务**（`huahai-config-dispatch`），不加开关，不改任何环境文件；
- **不改盒子程序**。WiFi 名称要等盒子装上 **2.4.0-ed2** 才有（盒子程序另有计划，发布见第 31 章）；之前盒子页 WiFi 一行照旧只有“改”，不显示“未知”之类的字。

**发布脚本不会执行迁移**：150 已在生产执行才能带 `--migrations-applied`，用户批准才能带 `--l2-approved`；没改 nginx，不带 `--nginx-done`。

```bash
F="--migrations-applied --l2-approved"
python3 scripts/release/deploy.py check $F                              # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name camera-small-fixes $F   # dry-run，看清改动；加 --yes 才执行
python3 scripts/release/deploy.py web --name camera-small-fixes-web $F   # 同样先 dry-run，再加 --yes
```

`check` 报“deploy/ 下 nginx 配置有变化”时说明这次发布还夹带了别的改动（比如 149 的 nginx 还没核对），先停下查清，不要为了过检查加 `--nginx-done`。

### 32.1 迁移 150（在代码之前）

`sql/baseline/next/150_camera_small_fixes.sql`，单个事务，可重复执行。依赖 120、135、149（缺哪个会拒绝并写明）。

- `farm.camera_schedules` 的约束 `camera_schedules_capture_hours_check` 从“每天 1–12 轮”放宽到 1–24 轮，钟点仍只能是 0–23；不改已有的行。拍照计划表很小，重建约束一瞬间；
- 盒子页读数函数 `farm.device_box_records(uuid)` 照 135 原样重建，只多一个顶层键 `wifi_ssid_hex`：这台盒子**最新一条** hello 里的 WiFi 名称（UTF-8 字节的小写 hex），不符合 `^([0-9a-f]{2}){1,32}$` 或没有这个键就给 `null`，不往回找旧的。属主、`SECURITY DEFINER`、`search_path` 和授权（只给运行账号）与 135 相同；
- 照写一遍 149 已给过的 hello 表三列读授权（重复执行无副作用），策略和索引沿用 149 的；
- 不新建表，不存 WiFi 密码（盒子也不报）；不改历史契约登记的对象，执行前后 `farm._history_contract_ok()` / `_hash()` 不变。

**第 1 步：取文件。** 本机仓库从发布提交取出迁移和回退两个文件，传到主机：

```bash
# 本机仓库
git archive --format=tar <发布提交> sql/baseline/next/150_camera_small_fixes.sql \
  sql/baseline/next/rollback/150_camera_small_fixes_down.sql > camera-small-fixes-<日期>.tar
# 传到物联网主机后（root）
S=/data/import/camera-small-fixes-<日期>; install -d -m 0700 "$S" && tar -xf camera-small-fixes-<日期>.tar -C "$S" \
  && sha256sum "$S"/sql/baseline/next/150_camera_small_fixes.sql "$S"/sql/baseline/next/rollback/150_camera_small_fixes_down.sql
```

两个摘要和本机算的对一遍，不一样就停。本机（macOS 用 `shasum -a 256`，Linux 用 `sha256sum`）：

```bash
for f in sql/baseline/next/150_camera_small_fixes.sql sql/baseline/next/rollback/150_camera_small_fixes_down.sql; do
  git show <发布提交>:"$f" | shasum -a 256; done
```

**第 2 步：确认 149 已执行，备份，记契约。**

```bash
pgdb huahai_iot -Atc "SELECT to_regclass('farm.camera_ptz_commands') IS NOT NULL"       # t；是 f 说明 149 没执行，停
pgdb huahai_iot -Atc "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='camera_schedules_capture_hours_check'"
                                                                                       # 应含 <= 12；已是 <= 24 说明 150 执行过，先查清
B=/data/backups/huahai-camera-small-fixes-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-150.dump" \
  && pgtoc < "$B/huahai_iot-before-150.dump" > "$B/huahai_iot-before-150.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-150.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 第一列必须是 t，记下第二列
```

把备份完整路径记进部署记录。

**第 3 步：临时库演练**（照 26.2：恢复时**不加** `--no-owner --no-acl`，否则契约一定是 `f`）。先照 26.2 确认 `huahai_iot_restore_test` 不存在或没人连着，再：

```bash
droptest() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" dropdb -U huahai_owner huahai_iot_restore_test'; }
created=; docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" createdb -U huahai_owner huahai_iot_restore_test' && created=1
[ -n "$created" ] && ( docker exec -i "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore --exit-on-error -U huahai_owner -d huahai_iot_restore_test' \
    < "$B/huahai_iot-before-150.dump" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/150_camera_small_fixes.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/150_camera_small_fixes.sql" || exit 1          # 可重复执行
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/rollback/150_camera_small_fixes_down.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/150_camera_small_fixes.sql" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
) && echo 演练全部通过
[ -n "$created" ] && droptest      # 只删这次自己建的临时库（里面是整份线上数据）；建库失败说明库已存在，不碰它
```

没有打印“演练全部通过”就停，回报，不要往下执行生产。打印出的两次契约必须都是 `t`、指纹相同，并和第 2 步记下的一样。

**第 4 步：用户同意后在生产执行**（单独粘贴这一段；`pgdb` 自带 `ON_ERROR_STOP=1` 和 `lock_timeout=5s`，150 文件里也设了 `lock_timeout 5s`、`statement_timeout 30s`）：

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/150_camera_small_fixes.sql" || exit 1 ) && echo 生产执行完成
```

没有打印“生产执行完成”就停。锁等不到会整体回滚，什么都没改，挑没人操作的时候再执行一次。

执行后核对：

```bash
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和第 2 步完全相同
pgdb huahai_iot -Atc "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='camera_schedules_capture_hours_check'" | grep -c '<= 24'   # 1
pgdb huahai_iot -Atc "SELECT pg_get_functiondef('farm.device_box_records(uuid)'::regprocedure)" | grep -c wifi_ssid_hex   # 不是 0
```

旧后端在 150 执行后照常工作（函数只多一个键，它不读）；旧后台仍限 12 轮，发完后端和网页才放开。**回退代码不会撤销 150**，要撤见 32.3。

### 32.2 上线后核对

1. 有相机的基地页打开摄像头，改“几点拍”：能选 12 个以上的钟点，存得上；刷新后还在。
2. 照片墙里盒子报了失败的那一轮马上显示“没拍到”（部分到了的显示“部分 x/y”），不再显示“等待中”；最近有新照片的相机不显示“掉线”；刚登记、只有一轮的相机不显示“掉线”。
3. 大屏的按钮里“摄像头”排第 2 个，在知识库前面（有相机的基地才有这个按钮）。
4. 设备 › 盒子页 › 设置：WiFi 盒子的 WiFi 一行，盒子还没装 2.4.0-ed2 时只有“改”；装上并重新联网后显示 WiFi 名称（中文名正常显示，解不开的字节显示成 �）。名称能打开盒子页的人都能看（用户 12-21 定），“改”只给有改 WiFi 权限的人；没名称又不能改的人不显示这一行。4G 盒子照旧显示“网络 4G”。
5. 新加的钟点短时间显示“等待中”再变“没收到”，不是故障：还在 2.3.0-ed2 的盒子每 6 小时才取一次拍照计划，平台却马上为新加的钟点建轮次，所以最多 6 小时内新钟点会先“等待中”、再“没收到”；盒子装上 2.4.0-ed2 后每 10 分钟取一次。

### 32.3 回退

新开的 shell 先照第 17 章重新定义 `PGC`、`pgdb` / `pgdump` / `pgtoc`，再设 `S=/data/import/camera-small-fixes-<日期>`（32.1 第 1 步的目录）；目录已经不在了就照 32.1 第 1 步重新取文件、对摘要。

1. 退网页和后端（`<发布日期>` 写 32 章发布那天的 YYYYMMDD；`--date` 不写时默认是今天，隔天回退一定要写）。先 dry-run 看清，再加 `--yes` 执行：

   ```bash
   python3 scripts/release/deploy.py rollback web --name camera-small-fixes-web --date <发布日期>
   python3 scripts/release/deploy.py rollback backend --name camera-small-fixes --date <发布日期>
   ```

   150 留着对旧代码无害（约束只是更宽，函数只多一个键），多数时候停在这一步就行。
2. 要撤数据库时，代码必须已经退回。**有哪台盒子的拍照计划超过 12 个钟点，回退脚本会拒绝**（报 `CAMERA_SCHEDULE_TOO_MANY_HOURS`，什么都不改）：不悄悄截断用户的计划，先和用户商量，在后台把那几台改到 12 个以内再退。先看能不能退、记契约、备份：

   ```bash
   pgdb huahai_iot -At <<'SQL'
   SELECT count(*) FROM farm.camera_schedules WHERE cardinality(capture_hours) > 12;
   SELECT farm._history_contract_ok(), farm._history_contract_hash();
   SQL
   ```

   第一行是 0 才往下做；记下第二行。照 32.1 第 2 步再备份一次（文件名换成 `before-150-down`），然后：

   ```bash
   ( pgdb huahai_iot < "$S/sql/baseline/next/rollback/150_camera_small_fixes_down.sql" || exit 1 ) && echo 回退执行完成
   pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和上面记下的完全相同
   pgdb huahai_iot -Atc "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='camera_schedules_capture_hours_check'" | grep -c '<= 12'   # 1
   ```

   回退脚本是单个事务、可重复执行，执行账号要是超级用户或带 BYPASSRLS（`huahai_owner` 可以，拍照计划表强制行级安全）；被拒绝时什么都没改。没有打印“回退执行完成”就停。
3. **要连 149 一起撤时，先撤 150，再撤 149**（30.6）：150 用着 149 给 hello 表的列授权、策略和索引，149 的回退会收回这些列授权，先撤 149 时盒子页读数函数会报没有权限，盒子页打不开。150 的回退不收这些，留给 149 的回退收。

## 33. 直接填写土壤化验值（迁移 152，2026-12-22 已上线，小程序只传了开发版）

**2026-12-22 已按本章上线**（PR #45，main `2f604a81`）：迁移 152、两层 nginx、后端 `manual-soil-npk`、网页 `manual-soil-npk-web`。152 在生产用时不到 1 秒，契约前后不变；临时库恢复约 17 分钟，在服务器上脱离会话跑。小程序开发版 `0.6.20-rc.20261221` 已上传，没设体验版、没提审、没发布。登录后的页面和小程序真机由用户核对。

没有化验单原件时，也能在后台（基地页地块行的“化验值”）和小程序（地块详情土壤养分卡片的“填写”）直接填碱解氮、有效磷、速效钾；公司大屏、小程序、保险公司页面、AI 报告按采样日期最新的一份显示。含迁移，属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 17 章定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。
设计稿 `docs/plans/MANUAL_SOIL_NUTRIENTS_DESIGN_20261221.md`，计划 `docs/plans/MANUAL_SOIL_NUTRIENTS_PLAN_20261221.md`，本机验收 `docs/plans/MANUAL_SOIL_NUTRIENTS_ACCEPTANCE_20261221.md`。

**顺序：取文件 → 备份 → 临时库演练 → 人工执行 152 → nginx 两层 → 后端 → 网页 → 小程序。** 不加开关，不改环境文件，不换盒子程序。

**编号：** 151 是设备进出库的迁移（另一条分支），和这份互不依赖，谁先执行都行；部署记录写全文件名，不只写编号。

**152 必须先于后端。** 新后端取化验值时会读新表，表不在的话公司大屏的地块画面、小程序地块详情、保险公司页面和 AI 报告都会报错。152 的前提是 150 已在生产执行（第 32 章），没执行时 152 会拒绝并写明；150 和 152 可以在同一个维护窗口里先后执行。

**发布脚本不会执行迁移、也不改 nginx**：两样都做完、核对过，才能带 `--migrations-applied`、`--nginx-done`；用户批准才能带 `--l2-approved`。

```bash
F="--migrations-applied --nginx-done --l2-approved"
python3 scripts/release/deploy.py check $F                               # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name manual-soil-npk $F       # dry-run，看清改动；加 --yes 才执行
python3 scripts/release/deploy.py web --name manual-soil-npk-web $F       # 同样先 dry-run，再加 --yes
```

### 33.1 迁移 152（在代码之前）

`sql/baseline/next/152_soil_nutrient_entries.sql`，单个事务，可重复执行。只新建两张表和一个触发器函数，不改现有的表、函数和历史契约登记的对象：

- `farm.soil_nutrient_entries`：一行是一块地的一次化验；只能挂地块，三项至少一项，大于 0、不超过 10000；
- `farm.soil_nutrient_entry_events`：修改记录，只追加；
- 两张表强制行级安全，按公司隔离，只授权给 `huahai_farm_runtime`，都没有 DELETE。

**第 1 步：取文件**（照 32.1 第 1 步，换成下面两个文件和目录 `/data/import/manual-soil-npk-<日期>`），两个摘要和本机算的一致才继续：

```bash
git archive --format=tar <发布提交> sql/baseline/next/152_soil_nutrient_entries.sql \
  sql/baseline/next/rollback/152_soil_nutrient_entries_down.sql > manual-soil-npk-<日期>.tar
```

**第 2 步：确认 150 已执行，备份，记契约。**

```bash
S=/data/import/manual-soil-npk-<日期>
pgdb huahai_iot -Atc "SELECT pg_get_functiondef('farm.device_box_records(uuid)'::regprocedure)" | grep -c wifi_ssid_hex   # 不是 0；是 0 说明 150 没执行，停
pgdb huahai_iot -Atc "SELECT to_regclass('farm.soil_nutrient_entries') IS NULL"          # t；是 f 说明 152 执行过，先查清
B=/data/backups/huahai-manual-soil-npk-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-152.dump" \
  && pgtoc < "$B/huahai_iot-before-152.dump" > "$B/huahai_iot-before-152.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-152.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 第一列必须是 t，记下第二列
```

把备份完整路径记进部署记录。

**第 3 步：临时库演练。** 先照 26.2 确认 `huahai_iot_restore_test` 不存在或没人连着；恢复时**不加** `--no-owner --no-acl`：

```bash
droptest() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" dropdb -U huahai_owner huahai_iot_restore_test'; }
created=; docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" createdb -U huahai_owner huahai_iot_restore_test' && created=1
[ -n "$created" ] && ( docker exec -i "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore --exit-on-error -U huahai_owner -d huahai_iot_restore_test' \
    < "$B/huahai_iot-before-152.dump" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/152_soil_nutrient_entries.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/152_soil_nutrient_entries.sql" || exit 1          # 可重复执行
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/rollback/152_soil_nutrient_entries_down.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/152_soil_nutrient_entries.sql" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
) && echo 演练全部通过
[ -n "$created" ] && droptest      # 只删这次自己建的临时库；建库失败说明库已存在，不碰它
```

没有打印“演练全部通过”就停，回报。两次契约必须都是 `t`、指纹相同，并和第 2 步记下的一样。

**第 4 步：用户同意后在生产执行**（单独粘贴这一段）：

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/152_soil_nutrient_entries.sql" || exit 1 ) && echo 生产执行完成
```

没有打印“生产执行完成”就停；锁等不到会整体回滚，什么都没改。执行后核对：

```bash
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和第 2 步完全相同
pgdb huahai_iot -Atc "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class
  WHERE oid IN ('farm.soil_nutrient_entries'::regclass, 'farm.soil_nutrient_entry_events'::regclass)"   # 两行都是 t|t
pgdb huahai_iot -Atc "SELECT has_table_privilege('huahai_farm_runtime','farm.soil_nutrient_entries','SELECT'),
  has_table_privilege('huahai_farm_runtime','farm.soil_nutrient_entries','INSERT'),
  has_column_privilege('huahai_farm_runtime','farm.soil_nutrient_entries','n_value','UPDATE'),
  has_table_privilege('huahai_farm_runtime','farm.soil_nutrient_entry_events','INSERT'),
  has_table_privilege('huahai_farm_runtime','farm.soil_nutrient_entries','DELETE'),
  has_table_privilege('huahai_farm_runtime','farm.soil_nutrient_entry_events','UPDATE')"                # t|t|t|t|f|f
```

旧后端不读新表，152 执行后照常工作。

### 33.2 nginx 两层

**只加下面 3 条，不要拿示例整份覆盖线上文件。** 加进**边缘和中继两层** `nginx-farm-route-map` 的第一个 map `$huahai_farm_route_allowed`，照抄示例 `deploy/farm/nginx-farm-route-map.conf.example` 里“直接填写的土壤化验值”下面三行（`<UUID>` 照示例写全）。每层改前备份，`nginx -t` 通过再 reload；先中继、后边缘。

```nginx
    "~^GET:/api/iot/farm/v1/organizations/<UUID>/units/<UUID>/soil-nutrient-entries$" 1;
    "~^POST:/api/iot/farm/v1/organizations/<UUID>/units/<UUID>/soil-nutrient-entries$" 1;
    "~^PATCH:/api/iot/farm/v1/organizations/<UUID>/units/<UUID>/soil-nutrient-entries/<UUID>$" 1;
```

发完后端再核对，**404 说明漏了一层或放错了地方**：

```bash
U=00000000-0000-4000-8000-000000000000; E="https://<后台域名>/api/iot/farm/v1/organizations/$U/units/$U/soil-nutrient-entries"
curl -s -o /dev/null -w '%{http_code} 列表\n' "$E"                # 401
curl -s -o /dev/null -w '%{http_code} 填写\n' -X POST "$E"        # 422：空内容先被内容校验挡下，说明已到后端；401、403 也算通
curl -s -o /dev/null -w '%{http_code} 修改\n' -X PATCH "$E/$U"    # 同上
```

### 33.3 小程序

小程序仓库 PR #17（main `40ecef2`），开发版 `0.6.20-rc.20261221`，2026-12-22 在后端和 nginx 都好了之后上传；体验版、提审、发布各是单独的步骤，每步都要用户另外同意。旧版小程序不受影响，照常显示化验值。

### 33.4 上线后核对

1. 后台“基地与设备 → 基地”，地块行有“化验值”（要有上传检测资料的权限）；塘没有。
2. 只填有真实化验结果的数，不为了试功能在生产里填假数：填的数会直接出现在保险公司页面和报告里。用户给了真实化验值就填那一份来核对；没有就只核对打得开、列表是空的。
3. 填好后公司大屏点开这块地，“土壤养分”显示这三个数和采样日期，不再是“还没有化验数据”；没有“查看化验单”。
4. 有“报告和检测资料”授权的保险公司预览里看得到同样的数，看不到修改记录。
5. AI 报告里的说明改成“…平台登记的化验结果”“实测数据和化验结果是依据”。**已经生成的报告不会自动变**，要在后台点“重新生成”。

### 33.5 回退

1. 退网页和后端（先 dry-run，再加 `--yes`；`--date` 写发布那天）：

   ```bash
   python3 scripts/release/deploy.py rollback web --name manual-soil-npk-web --date <发布日期>
   python3 scripts/release/deploy.py rollback backend --name manual-soil-npk --date <发布日期>
   ```

   退回后直接填的数不再显示，数据还在表里，再发新代码就回来。已上传的新版小程序点“填写”会写“这块地不存在，或你没有查看权限”（旧后端回 404，不是权限被收了），其余页面正常。nginx 三条留着无害（旧代码只回 404）。多数时候停在这一步。
2. 要撤数据库时，**代码必须已经退回**。表里有数据时回退脚本会拒绝，什么都不改；先和用户商量、导出备份，不要自己清空。没有数据时照 33.1 第 2 步先备份、记契约，再：

   ```bash
   ( pgdb huahai_iot < "$S/sql/baseline/next/rollback/152_soil_nutrient_entries_down.sql" || exit 1 ) && echo 回退执行完成
   pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和执行前完全相同
   ```

   要连 150 一起撤时，先撤 152，再撤 150。

## 34. 设备进出库 第一步（迁移 151，2026-12-22 已上线，拍单识别没开）

**2026-12-22 已按 34.1–34.3 上线**（PR #47 + #49，main `e6f322d1`）：迁移 151、两层 nginx、后端 `device-stock-2`、网页 `device-stock-web`。第一次上线因函数重名后台停了约 3 分钟，已撤回，改名后重新上线（经过见 34.1）。34.4 的拍单识别**没开**：要先用真实合同试过、用户认可，再另外征得同意。登录后的页面由用户核对。

平台超管在“基地与设备 › 进出库”里拍单进货、看库存、出库到公司，每台设备一个编号。含迁移、两层 nginx、新的系统账号和对外发送合同照片，属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 17 章（第 20 章也有同一份）定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。
设计 `docs/plans/DEVICE_STOCK_SHIPPING_DESIGN_20261214.md`，计划 `docs/plans/DEVICE_STOCK_STEP1_PLAN_20261221.md`，本机验收 `docs/plans/DEVICE_STOCK_STEP1_ACCEPTANCE_20261221.md`。

分两次上，两次分别征得同意：

1. **先上台账（34.1–34.3）**：迁移 → 两层 nginx → 后端 → 网页。识别开关不写就是关：照片照样能传、能存，内容手工填。
2. **再开拍单识别（34.4）**：先用真实合同在本机试过，用户认可读得准，再装识别进程、开开关。

151 和 152（土壤化验值）互不依赖，谁先执行都行；但 main 的后端代码两样都用到，**发后端之前 151、152 都要执行过**（152 见第 33 章）。

### 34.1 迁移 151（在代码之前）

`sql/baseline/next/151_device_stock.sql`，单个事务，可重复执行。依赖 007、016、070、110。

- 新 schema `stock`（13 张表、3 个视图）、29 个 `admin_rpc.stock_*` 函数、3 个识别函数、角色 `huahai_stock_recognition`（不能登录）；
- `billing.features` 加一行 `STOCK_DOCUMENT`（进出库拍单识别，平台承担），已有就不动；
- 不改现有表和函数。建外键时会在 `iot.organizations` 上短暂加锁：挡写不挡读，5 秒等不到就整体回滚，什么都没改；
- 不涉及历史契约登记的对象，执行前后 `farm._history_contract_ok()` / `_hash()` 应当不变。
- 后台启动核对（`admin_rpc.*_contract_status()`）执行前后必须一字不差。2026-12-22 第一次上线就栽在这里：进货单函数原来叫 `stock_receipt*`，而 phase4/phase5 核对不许 `admin_rpc` 里有名字带 `receipt` 的函数，执行 151 后重启后台，新旧代码都起不来，停了约 3 分钟，撤掉 151 后恢复。现已改名 `stock_purchase*`，CI 有 `tests/admin/test_admin_rpc_reserved_names.py` 拦这类名字。

照 30.1 的四步做（取文件并核对摘要 → 备份并记下契约 → 临时库演练“执行 → 再执行 → 回退 → 执行” → 用户同意后执行），把文件名换成 `151_device_stock.sql` 和 `151_device_stock_down.sql`，备份目录换成 `/data/backups/huahai-stock-<日期时间>`。演练和线上执行，都在 151 之前和之后各跑一次后台启动核对；之后那次不过就马上回退，**不要重启后台**。脚本从发布提交取出，和迁移文件一起传到 `$S`：

```bash
bash "$S/scripts/check_admin_startup.sh" huahai_iot_restore_test      # 演练；线上执行后换成 huahai_iot。应输出“启动核对通过”
```

第 2 步不用查 148、149，改查：

```bash
pgdb huahai_iot -Atc "SELECT to_regnamespace('stock') IS NULL"      # t；是 f 说明 151 已经执行过，先查清
```

执行后核对：

```bash
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"            # 和执行前完全相同
pgdb huahai_iot -Atc "SELECT count(*) FROM stock.models"                                            # 0
pgdb huahai_iot -Atc "SELECT rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = 'huahai_stock_recognition'"   # f|f
pgdb huahai_iot -Atc "SELECT has_schema_privilege('huahai_farm_runtime','stock','USAGE'), has_schema_privilege('huahai_admin_login','stock','USAGE')"   # f|f
pgdb huahai_iot -Atc "SELECT payer FROM billing.features WHERE feature_code = 'STOCK_DOCUMENT'"      # PLATFORM
```

### 34.2 两层 nginx

先中继、后边缘，每层改前备份原文件，`nginx -t` 通过再 `nginx -s reload`。旧代码遇到新路径只回 404，先加没有影响。

1. 后台路由清单（`$huahai_admin_route_allowed` 那份 map）加 `deploy/nginx-admin-route-map.conf.example` 里带 `/stock/` 的 29 行。农事那份 map 默认沿用它，不用另加。
2. vhost 只加一段：示例 `deploy/farm/nginx-admin-relay-farm-vhost.conf.example`、`nginx-admin-edge-farm-vhost.conf.example` 里“进出库单据”下面的那个 `location`，放在 `location ^~ /api/iot/admin/v1/ {` 里面。只有传文件这一个路径放宽到 12 MB，其他仍是 256 KB。**不整份替换。**
3. 看一眼边缘现网的 CSP：`img-src` 和 `frame-src` 都要有 `blob:`，没有的话照片和 PDF 显示不出来。

加了之后没登录访问应是 401，不是 404：

```bash
curl -s -o /dev/null -w '%{http_code}\n' "https://<后台域名>/api/iot/admin/v1/stock/models"      # 代码发布前 404，发布后 401
```

### 34.3 后端和网页

```bash
F="--migrations-applied --nginx-done --deploy-reviewed --l2-approved"
python3 scripts/release/deploy.py check $F                              # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name device-stock-2 $F      # 名字 device-stock 是失败那次用掉的；dry-run，看清改动；加 --yes 才执行
python3 scripts/release/deploy.py web --name device-stock-web $F        # 同样先 dry-run，再加 --yes
```

发完用平台超管走一遍：能看到“进出库”；传一张照片，传完直接打开核对页、能看到原图，返回后在“待核对”里点“不要了”。不要在线上录测试型号或测试单：型号删不掉，开过单迁移就退不了。用公司账号看不到这个菜单，直接访问接口是 403。

### 34.4 开拍单识别

前提：真实合同试识别的结果用户已经认可；线上后端已带千位逗号修复（`device-stock-2` 没有，下面有一行检查），否则上千元的金额都读成空白。单元和环境文件示例：`deploy/farm/huahai-stock-recognition.service.example`、`deploy/farm/stock-recognition.env.example`。

```bash
U=huahai-stock-recognition; O="-o $U -g $U"; C=/etc/huahai-stock-recognition
R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin)
VPY=/opt/huahai-iot-platform/.venv/bin/python            # 和 huahai-iot-admin 单元 ExecStart 里不同时，换成那一个
test -f "$R/src/huahai_iot_farm/stock_document_worker.py" || echo "线上 release 没有识别代码，停"
grep -q _GROUPED "$R/src/huahai_iot_farm/stock_document_provider.py" || echo "线上 release 没有千位逗号修复，停"
useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /sbin/nologin $U
install -d $O -m 0700 "$C"
install $O -m 0600 "$R/deploy/farm/stock-recognition.env.example" "$C/stock-recognition.env"
install $O -m 0600 /etc/huahai-iot-admin/farm-vision.key "$C/vision.key"          # 以后换百炼密钥，这一份要一起换
install $O -m 0600 /etc/huahai-iot-admin/billing-meter.token "$C/billing-meter.token"
( umask 077; openssl rand -hex 32 | tr -d '\n' > "$C/postgres.password" ); chown $U:$U "$C/postgres.password"
cd "$R" && PYTHONPATH="$R/src" "$VPY" scripts/provision_sensor_database_login.py --service stock-recognition \
  --dsn 'host=127.0.0.1 port=5432 dbname=huahai_iot user=huahai_owner' --password-file <huahai_owner 口令文件> \
  --expected-database huahai_iot --service-password-file "$C/postgres.password"
# 应输出 READY_NOT_APPLIED；同一条命令末尾加 --apply 再跑一次，应输出 CONFIGURED_NOT_STARTED
stat -c '%a %U %n' "$C"/*                                 # 都是 600 huahai-stock-recognition
```

不要 `cat` 口令、密钥、令牌文件，不要贴进聊天、工单、提交。装单元，开关还是关的，先看它能不能连上库：

```bash
install -m 0644 "$R/deploy/farm/$U.service.example" "/etc/systemd/system/$U.service"
last=$(ls -1 /etc/systemd/system/huahai-iot-admin.service.d | grep '\.conf$' | LC_ALL=C sort | tail -n1)
install -d -m 0755 "/etc/systemd/system/$U.service.d"
install -m 0644 "/etc/systemd/system/huahai-iot-admin.service.d/$last" "/etc/systemd/system/$U.service.d/$last"
cat "/etc/systemd/system/$U.service.d/$last"              # 只有 [Service]、WorkingDirectory=、EnvironmentFile= 三行
systemctl daemon-reload && systemctl enable --now $U
journalctl -u $U -n 20 --no-pager                         # 应有 “stock recognition is off; idle”，没有 Traceback
```

打开开关要改**两处**，只开一边不行（只开后台：单据一直排队；只开进程：单据不会排队）：

1. `$C/stock-recognition.env` 里 `HUAI_STOCK_RECOGNITION_ENABLED=true`；
2. `/etc/huahai-iot-admin/admin.env` 加一行 `HUAI_STOCK_RECOGNITION_ENABLED=true`（改前留 `.bak`）；
3. `systemctl restart huahai-stock-recognition huahai-iot-admin`，后台健康检查 200。

然后拍一张合同：几十秒内变成“可以核对”；“AI 用量与成本”页出现一笔“进出库拍单识别”，平台承担。

这个单元在发布脚本的可选单元清单里：以后发布、回滚自动切目录，只 `try-restart`，不作闸门。它收到停止信号会先做完手上那份单据，最长约 15 分钟，发布不会等它。

### 34.5 出问题时

- **只停识别**：两处开关改回 `false` 并重启。没做完的单据照样能打开、手工填、丢弃。
- **回退代码**：`deploy.py rollback backend` 和网页回滚。数据库和 nginx 不用动，旧代码不碰它们。
- **后台起不来、日志是 `POSTGRES_ADMIN_…_CONTRACT_INVALID`**：是数据库没过启动核对，换代码没用。台账还空着就马上执行 151 的回退脚本，再重启 `huahai-iot-admin`。
- **回退迁移**：只有一张进货单、出库单、配件盘点都没有时才退得了，脚本会自己检查；退之前先回代码，并停掉识别服务、删掉 `huahai_stock_recognition_login`。有了真实台账就只退代码，不退数据库。

## 35. 果园摄像头第 2 期：AI 看照片和存证（迁移 153，2026-12-23 已上线，AI 没打开）

**2026-12-23 06:06–06:10（服务器时间）已按 35.1–35.3 上线**（PR #48，main `719cfb8a`）：迁移 153、两层 nginx、后端 `camera-ai`、网页 `camera-ai-web`、新任务 `huahai-farm-camera-ai`（在跑，两个开关都是 `false`，没调用过模型）。每日摘要已补到 12-22，三天核对都是“对得上”，所以 **153 已经退不掉了**（35.6）。**没做：35.4 全部**（平台后台填价格、加 15 点和 AI 轮次、打开开关、登记功能），要用户单独同意；登录后的页面还没看过。

AI 看每天 11 点和 15 点两轮照片，便宜的模型先看，看着不对的再交给好模型复核；后台基地页显示结论和整季变化，每天给照片和结论算一个摘要，公司负责人可以随时核对有没有被改过、换过（有数据库最高权限的人把那天到最新一天的摘要全部重算，核对查不出，见 35.5）。含迁移、会花钱，属 **L2**：每一步执行前都要用户当次同意。数据库命令用第 17 章定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。
设计 `docs/plans/ORCHARD_CAMERA_DESIGN_20261210.md` §5.5、§5.6、§5.8，计划 `docs/plans/ORCHARD_CAMERA_PHASE2_PLAN_20261221.md`，本机验收 `docs/plans/ORCHARD_CAMERA_PHASE2_ACCEPTANCE_20261221.md`。

**顺序：核对 151、152 → 取文件 → 备份 → 临时库演练 → 人工执行 153 → nginx 两层 → 后端 → 网页 → 装新任务（开关关着）→ 填价格 → 加拍照轮次 → 打开开关。** 第一次花钱在最后一步，每张最多约 0.08 元，张数按 35.4 第 3 步数。

- **先核对 151 和 152。** main 的后端代码两样都用到，从 main 发布会把“设备进出库”（第 34 章）和“直接填写土壤化验值”（第 33 章）一起带上。`pgdb huahai_iot -Atc "SELECT to_regnamespace('stock') IS NOT NULL, to_regclass('farm.soil_nutrient_entries') IS NOT NULL"` 要是 `t|t`；哪个是 f 就先做完那一章。153 本身不依赖它们。
- **153 必须先于后端。** 新后端启动时会核对 153 的表和函数，没有就**起不来**：农事接口和所有农事任务都会停。
- **后端和网页要连着发。** 发完到打开开关之前，AI 轮次的照片下面会写“等待分析”，不是故障。例行任务一换新代码，几分钟内就会补算摘要；从那以后 153 就退不掉了（35.6）。
- **不改盒子程序。**

**发布脚本不会执行迁移、不改 nginx、不装新单元**：做完、核对过，才能带对应的参数。

```bash
F="--migrations-applied --nginx-done --deploy-reviewed --l2-approved"
python3 scripts/release/deploy.py check $F                          # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name camera-ai $F        # dry-run，看清改动；加 --yes 才执行
python3 scripts/release/deploy.py web --name camera-ai-web $F        # 同样先 dry-run，再加 --yes
```

### 35.1 迁移 153（在代码之前）

`sql/baseline/next/153_orchard_camera_ai.sql`，单个事务，可重复执行。依赖 120、121、122：

- 新建三张表：发给模型前的占位、AI 结论、每日摘要；都强制行级安全、按公司隔离。运行账号对前两张只能读和新增，对摘要只能读；
- 新建物候日记视图、算摘要和核对摘要的函数；
- `farm.camera_photos` 加一个索引，两张新表有指向它的外键。执行时会短暂挡住收图写入，盒子会自己重传；
- 重建 `farm.runtime_task_scopes`：照 122 原文，加上新任务一支，并让相机都拆了的公司也能补算摘要；
- 不改历史契约登记的对象，执行前后 `farm._history_contract_ok()` / `_hash()` 不变。

**第 1 步：取文件**（照 32.1 第 1 步，目录 `/data/import/camera-ai-<日期>`），两个摘要和本机算的一致才继续：

```bash
git archive --format=tar <发布提交> sql/baseline/next/153_orchard_camera_ai.sql \
  sql/baseline/next/rollback/153_orchard_camera_ai_down.sql > camera-ai-<日期>.tar
```

**第 2 步：核对线上现状，备份，记契约。**

```bash
S=/data/import/camera-ai-<日期>
pgdb huahai_iot -Atc "SELECT to_regclass('farm.camera_ai_judgments') IS NULL"          # t；是 f 说明 153 执行过，先查清
pgdb huahai_iot -Atc "SELECT md5(prosrc) FROM pg_proc WHERE oid='farm.runtime_task_scopes(text,uuid,uuid,integer)'::regprocedure"
#  必须是 7e9f389cffb140f278cef38d1f266865（122 的原文）。不是就停：线上这个函数被别的改动动过，153 会把那次改动冲掉
B=/data/backups/huahai-camera-ai-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-153.dump" \
  && pgtoc < "$B/huahai_iot-before-153.dump" > "$B/huahai_iot-before-153.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-153.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 第一列必须是 t，记下第二列
```

把备份完整路径记进部署记录。

**第 3 步：临时库演练。** 先照 26.2 确认 `huahai_iot_restore_test` 不存在或没人连着；恢复时**不加** `--no-owner --no-acl`：

```bash
droptest() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" dropdb -U huahai_owner huahai_iot_restore_test'; }
created=; docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" createdb -U huahai_owner huahai_iot_restore_test' && created=1
[ -n "$created" ] && ( docker exec -i "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore --exit-on-error -U huahai_owner -d huahai_iot_restore_test' \
    < "$B/huahai_iot-before-153.dump" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/153_orchard_camera_ai.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/153_orchard_camera_ai.sql" || exit 1          # 可重复执行
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/rollback/153_orchard_camera_ai_down.sql" || exit 1
  pgdb huahai_iot_restore_test < "$S/sql/baseline/next/153_orchard_camera_ai.sql" || exit 1
  pgdb huahai_iot_restore_test -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
) && echo 演练全部通过
[ -n "$created" ] && droptest      # 只删这次自己建的临时库；建库失败说明库已存在，不碰它
```

没有打印“演练全部通过”就停，回报。两次契约必须都是 `t`、指纹相同，并和第 2 步记下的一样。

演练和线上执行，153 之前和之后都要再跑一次后台启动核对，两次输出要一样；不一样就回退、不要重启后台。脚本从发布提交取出，和迁移文件一起传到 `$S`：`bash "$S/scripts/check_admin_startup.sh" <库名>`。2026-12-23 实测：恢复临时库约 20 分钟，153 本身不到 0.5 秒。

**第 4 步：用户同意后在生产执行**（单独粘贴这一段；避开整点后 5 分钟，那时盒子正在传照片）：

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/153_orchard_camera_ai.sql" || exit 1 ) && echo 生产执行完成
```

没有打印“生产执行完成”就停；锁等不到会整体回滚，什么都没改。执行后核对：

```bash
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和第 2 步完全相同
pgdb huahai_iot -Atc "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid IN
  ('farm.camera_ai_claims'::regclass,'farm.camera_ai_judgments'::regclass,'farm.camera_evidence_days'::regclass)"   # 三行都是 t|t
pgdb huahai_iot -Atc "SELECT has_table_privilege('huahai_farm_runtime','farm.camera_ai_judgments','SELECT'),
  has_table_privilege('huahai_farm_runtime','farm.camera_ai_judgments','UPDATE'),
  has_table_privilege('huahai_farm_runtime','farm.camera_ai_judgments','DELETE'),
  has_table_privilege('huahai_farm_runtime','farm.camera_evidence_days','INSERT')"                                  # t|f|f|f
```

旧后端不读新表，153 执行后照常工作。

### 35.2 nginx 两层

**只加下面 3 条，不要拿示例整份覆盖线上文件。** 加进**边缘和中继两层** `nginx-farm-route-map` 的第一个 map `$huahai_farm_route_allowed`，照抄示例 `deploy/farm/nginx-farm-route-map.conf.example` 里“果园摄像头第 2 期”下面三行（`<UUID>` 照示例写全）。每层改前备份，`nginx -t` 通过再 reload；先中继、后边缘。

```nginx
    "~^GET:/api/iot/farm/v1/organizations/<UUID>/units/<UUID>/camera-season$" 1;
    "~^GET:/api/iot/farm/v1/organizations/<UUID>/camera-evidence$" 1;
    "~^GET:/api/iot/farm/v1/organizations/<UUID>/camera-evidence/[0-9]{4}-[0-9]{2}-[0-9]{2}$" 1;
```

发完后端再核对，**404 说明漏了一层或放错了地方**：

```bash
U=00000000-0000-4000-8000-000000000000; O="https://<后台域名>/api/iot/farm/v1/organizations/$U"
for p in "units/$U/camera-season" camera-evidence camera-evidence/2026-12-21; do curl -s -o /dev/null -w "%{http_code} $p\n" "$O/$p"; done   # 都是 401
```

### 35.3 装新任务，两个开关先关着

后端发完再装。照 25.6：单元文件、**第一份 drop-in**、环境文件都要人工放。漏了 drop-in，它会一直跑旧目录的代码，发布脚本以后也不管它。

```bash
R=$(systemctl show -p WorkingDirectory --value huahai-iot-admin); cat "$R/RELEASE-SHA.txt"   # 应是这次发布的提交
test -f "$R/src/huahai_iot_farm/camera_ai_worker.py" || echo "线上 release 没有这个任务，停"
last=$(ls -1 /etc/systemd/system/huahai-iot-admin.service.d | grep '\.conf$' | LC_ALL=C sort | tail -n1); u=huahai-farm-camera-ai
cat "/etc/systemd/system/huahai-iot-admin.service.d/$last"   # 只有 [Service]、WorkingDirectory=、EnvironmentFile= 三行
install -m 0644 "$R/deploy/farm/$u.service.example" "/etc/systemd/system/$u.service"
install -d -m 0755 "/etc/systemd/system/$u.service.d"
install -m 0644 "/etc/systemd/system/huahai-iot-admin.service.d/$last" "/etc/systemd/system/$u.service.d/$last"
install -m 0600 -o huahai-iot-admin -g huahai-iot-admin "$R/deploy/farm/farm-camera-ai.env.example" /etc/huahai-iot-admin/farm-camera-ai.env
```

在 `/etc/huahai-iot-admin/farm-camera-ai.env` 填三项，**两个开关保持 `false`**：

- `HUAI_FARM_TASK_INTERVAL_SECONDS=60`；
- `HUAI_FARM_CAMERA_STORAGE_ROOT=` 和 `farm-api.env` 里同一个值；
- `HUAI_CAMERA_AI_PRICES=` 两个模型的单价，照示例的写法，填当天百炼官网的价。少一个价，打开开关后启动会失败。

单元 `ExecStart` 的路径若和线上平台环境不同，先换掉，再启动：

```bash
systemctl daemon-reload && systemctl enable --now huahai-farm-camera-ai && sleep 90
systemctl is-active huahai-farm-camera-ai                                  # active
journalctl -u huahai-farm-camera-ai -n 30 --no-pager                       # 没有 Traceback
pgdb huahai_iot -Atc "SELECT count(*) FROM farm.camera_ai_claims"          # 0：开关关着什么都不做
```

**照片目录要放在挂载点的子目录里**（现在是 `/data/huahai-camera/photos`，符合）。目录本身就是挂载点时，数据盘没挂上会看到一个空目录，核对会误报成照片全部不见了。

### 35.4 打开（第一次花钱，单独征求同意）

1. 平台后台“AI 用量”里给 `qwen3.8-max-0902` 填价格，和上面的单价一致。
2. 基地页“摄像头 → 拍照计划”：“几点拍”加上 15 点，“交给 AI 的轮次”选 11 点和 15 点。只对以后的轮次有效。
3. **先数清打开后会看多少张**：任务会把 7 天内收到、当时就标成交给 AI 的照片一起看掉（没存过拍照计划的盒子，默认就是 11 点和 15 点）。同时看地块登记的作物：不是龙眼或荔枝会记成“未分析”，以后补登记也不再看这几张。

   ```bash
   pgdb huahai_iot -c "SELECT u.name, f.crop_code, count(*) FROM farm.camera_photos p
     JOIN farm.camera_rounds r USING (round_id) JOIN farm.production_units u ON u.unit_id=p.unit_id
     LEFT JOIN farm.field_profiles f ON f.unit_id=p.unit_id
     WHERE r.ai_round AND p.kind='DAY_ROUND' AND p.received_at > now()-interval '7 days' GROUP BY 1,2"
   ```

   每张最多约 0.08 元。张数比想的多就先停，问用户。
4. 把环境文件里两个开关改成 `true`，`systemctl restart huahai-farm-camera-ai`，`is-active` 仍是 active；起不来先看日志，多半是缺价格或密钥文件读不到。
5. 等下一个 AI 轮次拍完，5 分钟内应看完。核对：

   ```bash
   pgdb huahai_iot -c "SELECT pass_no, role, status, error_code, count(*), sum(cost_yuan) FROM farm.camera_ai_judgments GROUP BY 1,2,3,4 ORDER BY 1,2,3"
   ```

   一轮 5 张，初筛 5 行；复核几行看照片，不固定。打开后先看的是 7 天内的积压，表里也算在一起：总花费按 35.4 第 3 步数出的张数乘 0.08 元估，超了就先关开关；积压看完后，一轮应在 2 角以内。`INVALID_RESULT` 的比例高（比如超过一成）说明模型常答非所问，会多花复核的钱，先告诉用户。
6. 平台后台“功能”页的“没登记”里会出现 `ORCHARD_CAMERA`，登记成“摄像头 AI 看图”、公司付费、倍率 1。

### 35.5 上线后核对

1. 基地页打开摄像头，点开 11 点或 15 点的照片：下面有“AI 分析”，写明“已复核”或“只经初筛”，每段标着模型名；其他钟点的照片没有这一块。
2. “整季变化”从第一天有结论起开始画；没拍照的日子留空，不连线。没有特写时写“按全景照片”。
3. 公司负责人在摄像头设置里有“存证”页签，过去每天一行；点“核对”显示“对得上”。别的成员没有这个页签。
4. **第二天早上再核对一次前一天的摘要**，这时里面才有第一批结论。
5. 大屏、小程序、保险公司页面这一期都看不到结论和摘要。
6. **一家公司一天最多调 300 次模型**（程序里写死，防盒子出错反复传照片时一直花钱），到了会写错误日志“今天已调满”，剩下的第二天再看。
7. 点“核对”会从那天一直验到最新一天。查不出的只有一种：有数据库最高权限的人把那天到最新一天的摘要全部重算（或删掉让系统重新补）；另外当天的记录要到第二天凌晨 2 点后才算进摘要，在那之前改的也查不出。要有外部对照，就隔一段时间把摘要导出来存到平台外：

   ```bash
   pgdb huahai_iot -Atc "SELECT organization_id, day, digest FROM farm.camera_evidence_days ORDER BY 1,2" > camera-evidence-$(date +%Y%m%d).txt
   ```

8. 以后日志里出现“摄像头存证对不上”或“照片文件被换过或不见了”，要当天查清：不会推送消息，只写错误日志、页面标红。

### 35.6 停用和回退

1. **只想停 AI：** 两个开关改回 `false`，重启 `huahai-farm-camera-ai`；或直接 `systemctl disable --now huahai-farm-camera-ai`。照片照拍照存，已有结论和每日摘要都还在。停用后 7 天内的 AI 轮次照片会写“等待分析”。
2. **退代码。先执行 `systemctl disable --now huahai-farm-camera-ai`**：它的第一份 drop-in 是人工放的，回滚脚本只会停它、不会禁用，主机一重启它会用新代码自己跑起来继续花钱。然后（先 dry-run，再加 `--yes`；`--date` 写发布那天）：

   ```bash
   python3 scripts/release/deploy.py rollback web --name camera-ai-web --date <发布日期>
   python3 scripts/release/deploy.py rollback backend --name camera-ai --date <发布日期>
   ```

   153 留着对旧代码无害。nginx 三条也可以留着。
3. **153 上线后基本退不掉。** 三张表里有任何数据，回退脚本都会拒绝，什么都不改；例行任务换成新代码后几分钟就会写入摘要。只有刚执行完迁移、后端还没发时能退：

   ```bash
   ( pgdb huahai_iot < "$S/sql/baseline/next/rollback/153_orchard_camera_ai_down.sql" || exit 1 ) && echo 回退执行完成
   pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和执行前完全相同
   ```

   结论和摘要是存证，不要为了回退去清空。真要撤，先和用户商量、另写迁移。

## 36. 塘读数函数提速（迁移 154，2026-12-24 已上线）

**2026-12-24 06:26（服务器时间）已在生产执行**（PR #59），和 155（16.13）一起，用同一份备份、同一次演练。备份、演练都通过；执行后按 3 家真实公司实查，读数 32 条，和执行前一样多，契约不变。现在线上塘少，用时看不出差别。

工作台、塘总览、提醒设置、保险公司首页都从 `farm.overview_iot` 取最新读数。它里面每口塘都把整个基地的采集通道重算一遍，塘越多越慢。154 改成每个基地只算一次，返回的内容和先后都不变。

只重建一个函数，不建表、不改数据。**不用发后端和网页，不改 nginx，不重启服务**；和代码谁先谁后都行。这个 154 是 `sql/baseline/next/` 里的，和老编号的 `sql/postgresql/farm/154_runtime_task_scopes.sql` 无关。属 **L2**：执行前要用户当次同意。数据库命令用第 17 章定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。

本机假数据量的用时（首页那行是机器同时在跑别的任务时量的）：

| | 执行前 | 执行后 |
|---|---|---|
| 函数，1 口塘 | 0.14 秒 | 0.14 秒 |
| 函数，20 口塘 | 1.5 秒 | 0.2 秒 |
| 函数，70 口塘 | 5.1 秒 | 0.4 秒 |
| 函数，170 口塘 | 12.6 秒 | 0.8 秒 |
| 保险公司首页，70 口塘 | 约 40 秒 | 约 5 秒 |

### 36.1 迁移 154

`sql/baseline/next/154_overview_channels_per_station.sql`，单个事务，可重复执行。只重建 `farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[])`，属主、授权、`search_path` 不变。执行前自己核对定义、属主和授权，和核对过的不一样就拒绝，什么都不改。这个函数不在历史契约里，执行前后 `farm._history_contract_ok()` / `_hash()` 不变。

**第 1 步：取文件**（照 32.1 第 1 步，目录 `/data/import/overview-speed-<日期>`），摘要和本机算的一致才继续：

```bash
git archive --format=tar <发布提交> sql/baseline/next/154_overview_channels_per_station.sql \
  sql/baseline/next/rollback/154_overview_channels_per_station_down.sql scripts/check_admin_startup.sh > overview-speed-<日期>.tar
```

**第 2 步：核对线上现状，备份，记契约。**

```bash
S=/data/import/overview-speed-<日期>
def154() { pgdb "$1" -Atc "SELECT md5(pg_get_functiondef(oid)), proowner::regrole, proacl FROM pg_proc WHERE oid='farm.overview_iot_pre_legacy_alert_102(uuid[],uuid[],integer[])'::regprocedure"; }
def154 huahai_iot
#  必须是 0f52900476514ad88947d731ff33f45c|huahai_farm_iot_read_owner|{huahai_farm_iot_read_owner=X/huahai_farm_iot_read_owner}
#  不是就停：线上这个函数被别的改动动过。开头是 1727c918 说明 154 已执行过
B=/data/backups/huahai-overview-speed-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-154.dump" \
  && pgtoc < "$B/huahai_iot-before-154.dump" > "$B/huahai_iot-before-154.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-154.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 第一列必须是 t，记下第二列
bash "$S/scripts/check_admin_startup.sh" huahai_iot                                         # 记下输出
```

把备份完整路径记进部署记录。

**第 3 步：临时库演练，并用真实数据比新旧返回。** 先照 26.2 确认 `huahai_iot_restore_test` 不存在或没人连着；恢复时**不加** `--no-owner --no-acl`，约 20 分钟。`compare.sql` 对每家公司查一遍全部塘和地块，输出条数和内容摘要，只在临时库跑：

```bash
cat > "$S/compare.sql" <<'SQL'
DO $$
DECLARE r record; ids uuid[]; got jsonb; t timestamptz;
BEGIN
  FOR r IN SELECT m.organization_id AS org, min(m.user_id::text) AS actor FROM farm.company_memberships m
           WHERE m.status='ACTIVE' AND m.scope_mode='ALL_COMPANY' GROUP BY 1 ORDER BY 1 LOOP
    PERFORM set_config('farm.actor_id', r.actor, true), set_config('farm.organization_id', r.org::text, true);
    SELECT array_agg(unit_id ORDER BY unit_id) INTO ids FROM farm.production_units
      WHERE organization_id=r.org AND farm.can_read_unit(unit_id);
    CONTINUE WHEN ids IS NULL;
    t := clock_timestamp();
    got := farm.overview_iot(ids, '{}', ARRAY[41201,41202,41203,41204,41206,41207,41208,41301,41302,41303,41304,41102]);
    RAISE NOTICE '用时 % %', r.org, clock_timestamp()-t;
    RAISE NOTICE '内容 % % 口塘 % 条读数 %', r.org, cardinality(ids), jsonb_array_length(got->'readings'), md5(got::text);
  END LOOP;
END $$;
SQL
T=huahai_iot_restore_test; UP="$S/sql/baseline/next/154_overview_channels_per_station.sql"; DOWN="$S/sql/baseline/next/rollback/154_overview_channels_per_station_down.sql"
look() { pgdb $T < "$S/compare.sql" > "$S/$1.txt" 2>&1 && grep -q '内容' "$S/$1.txt" && grep '内容' "$S/$1.txt" > "$S/$1.content"; }
droptest() { docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" dropdb -U huahai_owner huahai_iot_restore_test'; }
created=; docker exec "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" createdb -U huahai_owner huahai_iot_restore_test' && created=1
[ -n "$created" ] && ( docker exec -i "$PGC" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" pg_restore --exit-on-error -U huahai_owner -d huahai_iot_restore_test' \
    < "$B/huahai_iot-before-154.dump" || exit 1
  pgdb $T -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  pgdb $T -qc "ANALYZE" || exit 1                                            # 刚恢复的库没有统计信息，不补上，前后执行计划可能不同，先后就对不上
  look before || exit 1
  pgdb $T < "$UP" || exit 1
  pgdb $T < "$UP" || exit 1                                                  # 可重复执行
  look after && cmp "$S/before.content" "$S/after.content" || exit 1         # 新旧返回一样
  pgdb $T < "$DOWN" || exit 1
  def154 $T | grep -q '^0f529004' || exit 1                                  # 退回原文
  pgdb $T < "$UP" || exit 1
  def154 $T || exit 1
  pgdb $T -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" || exit 1
  bash "$S/scripts/check_admin_startup.sh" $T || exit 1
) && echo 演练全部通过
grep '用时' "$S/before.txt" "$S/after.txt"; cat "$S/after.content"             # 真实数据的用时和条数
[ -n "$created" ] && droptest      # 只删这次自己建的临时库；建库失败说明库已存在，不碰它
```

没有打印“演练全部通过”就停，回报。两次契约必须都是 `t`、指纹相同，并和第 2 步记下的一样；启动核对除库名外和第 2 步一样。`after.content` 里有盒子的公司，读数条数不该是 0，是 0 说明没比到东西。

**第 4 步：用户同意后在生产执行**（单独粘贴这一段）：

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/154_overview_channels_per_station.sql" || exit 1 ) && echo 生产执行完成
```

没有打印“生产执行完成”就停；锁等不到会整体回滚，什么都没改。执行后核对：

```bash
def154 huahai_iot                                                                           # 开头是 1727c918，后两列和第 2 步一样
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"    # 和第 2 步完全相同
bash "$S/scripts/check_admin_startup.sh" huahai_iot                                         # 和第 2 步一样
```

再打开工作台、提醒设置、保险公司首页各看一眼：读数和执行前一样。

### 36.2 回退

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/rollback/154_overview_channels_per_station_down.sql" || exit 1 ) && echo 已回退
```

函数换回原文，页面变回原来的速度，数据不受影响，不用动代码和服务，什么时候都能退。原文来自老编号的 `sql/postgresql/farm/174_current_outer_readers.sql`；以后要回退那个 174，先回退 154，它的回退脚本只认自己的原文。

## 37. 系统审计按页读（迁移 156，2026-12-24 已上线）

**2026-12-24 07:23（服务器时间）已在生产执行**（PR #67），随后发后端和网页（同批还有塘总览地块显示 PR #66）。备份、临时库演练都通过：真实审计 26,382 条逐页拼起来和整表一样；执行后契约不变。线上每次读取 0.5–0.85 秒（原来 1.6–4.6 秒）。

“系统审计”原来每翻一页、每换一个条件都把整张审计表读一遍，线上两万六千多行，一次 1.6–2.6 秒，搜索约 4.6 秒。改成在库里筛选、切页，只取要看的那一页。显示的内容、次序、总数和谁能看什么都不变（唯一差别：搜索不分大小写用库里的 `lower()`，德文 ß 这类字母不再当成 ss）。

本机 2.6 万行、2 家公司：0.5–1.2 秒 → 0.15–0.23 秒，9 种条件的结果逐条一样。审计里出现过的公司每多一家，要多核对一次权限（本机约 0.035 秒）；选定一家公司时只核对它。

属 **L2**：合并、执行迁移、发布都要用户同意。数据库命令用第 17 章定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。

- `sql/baseline/next/156_audit_event_page.sql`，单个事务，可重复执行。只新加两个函数 `admin_rpc.audit_event_organizations()`、`admin_rpc.page_audit_events(jsonb,integer,integer)`，属主 `huahai_admin_data_rpc_owner`，只授 `huahai_admin_login`。不建表、不改数据、不动原来的 `list_audit_events()`，不用重启服务。
- **先执行迁移，再发后端**。次序反了页面也不会错：没有这两个函数时照旧整表读取，只是慢。不改 nginx。

**第 1 步：取文件**（照 32.1 第 1 步，目录 `/data/import/audit-page-<日期>`），摘要和本机算的一致才继续：

```bash
git archive --format=tar <发布提交> sql/baseline/next/156_audit_event_page.sql \
  sql/baseline/next/rollback/156_audit_event_page_down.sql scripts/check_admin_startup.sh > audit-page-<日期>.tar
```

**第 2 步：核对、备份。**

```bash
S=/data/import/audit-page-<日期>
def156() { pgdb "$1" -Atc "SELECT oid::regprocedure, proowner::regrole, proacl FROM pg_proc WHERE proname IN ('page_audit_events','audit_event_organizations') ORDER BY 1" </dev/null; }
def156 huahai_iot                                                       # 没有输出＝还没执行过
B=/data/backups/huahai-audit-page-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-156.dump" \
  && pgtoc < "$B/huahai_iot-before-156.dump" > "$B/huahai_iot-before-156.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-156.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" </dev/null
bash "$S/scripts/check_admin_startup.sh" huahai_iot
```

**第 3 步：临时库演练**：照 16.13 第 3 步恢复备份到 `huahai_iot_restore_test`（不加 `--no-owner --no-acl`），依次跑 执行、再执行、回退、再执行，然后 `def156`、契约、启动核对都和预期一致，最后删掉临时库。

**第 4 步：用户同意后在生产执行，并核对**：

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/156_audit_event_page.sql" || exit 1 ) && echo 生产执行完成
def156 huahai_iot                                                       # 两行，属主和授权如上
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()" </dev/null   # 和第 2 步相同
bash "$S/scripts/check_admin_startup.sh" huahai_iot                     # 和第 2 步一样
```

**第 5 步：发后端**（`deploy.py`，带 `--migrations-applied --l2-approved`），再打开“系统审计”翻页、筛选、搜索各看一次。

**回退**：代码和迁移退哪个、先后都行，数据不受影响。

```bash
( pgdb huahai_iot < "$S/sql/baseline/next/rollback/156_audit_event_page_down.sql" || exit 1 ) && echo 已回退
```

## 38. 盒子联网方式：4G 和 WiFi 都能在后台填（迁移 157、158，2026-12-31 已上线）

后台盒子页可以给 ED2 盒子选主用和备用的网、填 WiFi；盒子每 10 分钟用签名请求向收图服务报一次联网状态，顺便取新设置。WiFi 密码在浏览器里用公钥加密，库里只有密文，**私钥只在收图服务手里**。收图服务解开后，用这台盒子的收图钥匙重新遮住再回给盒子，并对设置内容签名：TLS 到边缘就结束，边缘到中继是 http，那一段看不到明文密码，内容被改过盒子也不收。WiFi 名称不遮。
设计 `docs/plans/BOX_NETWORK_SWITCH_DESIGN_20261226.md`，计划 `docs/plans/BOX_NETWORK_SWITCH_PLAN_20261231.md`。属 **L2**：合并、执行迁移、改 nginx、发布，每一步都要用户当次同意。数据库命令用第 17 章定义的 `PGC`、`pgdb` / `pgdump` / `pgtoc`，在物联网主机 root shell 里执行。

**顺序：取文件 → 备份 → 临时库演练 → 人工执行迁移 → 核对 `cryptography` → 生成钥匙、改环境文件 → 两层 nginx → 后端（带收图服务）→ 网页 → 核对。**

- **157、158 都要先于新代码**：没有 158，插 USB 换不了程序（取不到程序文件，也顶不掉卡住的升级）。157 更要紧：没有它，收图服务的新地址一律回 503，每小时的清理也会记一条警告；收图不受影响。先执行这两个迁移，对线上旧代码没有影响。
- **只发平台、不换盒子程序时，盒子页不会出现可以远程改的联网方式**：盒子要装 2.5.0-ed2、并报过一次联网状态才算支持。盒子程序另外发布，要用户单独同意。
- **发布脚本不会执行迁移、不改 nginx、不改环境文件**。`check`、`backend`、`web` 都要带下面四个参数，每个都是人工确认，没做到就不能带：

| 参数 | 什么时候能带 |
|---|---|
| `--migrations-applied` | 38.1 已在生产执行并核对 |
| `--nginx-done` | 38.4 两层都加好、reload 过 |
| `--deploy-reviewed` | 38.2 核对过，38.3 的钥匙和两份环境文件已改好 |
| `--l2-approved` | PR 里有用户同意上线的记录 |

```bash
F="--migrations-applied --nginx-done --deploy-reviewed --l2-approved"
python3 scripts/release/deploy.py check $F                          # zsh 里写 ${=F}
python3 scripts/release/deploy.py backend --name box-network $F      # dry-run，看清改动；加 --yes 才执行
python3 scripts/release/deploy.py web --name box-network-web $F      # 同样先 dry-run，再加 --yes
```

### 38.1 迁移（在代码之前）

- **157** `sql/baseline/next/157_gateway_network_settings.sql`：单个事务，可重复执行。依赖 121、149，缺哪个会拒绝并写明。新建联网设置、联网报告、联网记录三张表（强制行级安全，不授给任何运行账号）和它们的函数，分别授给农事接口账号和收图账号。自动换网的记录每台盒子每小时最多记 6 条、只留 180 天（下次记录时顺手删，不用另设定时任务）；谁改过、换成没换成的记录一直留着。不改已有的表和函数，不动历史契约。
- **158** `sql/baseline/next/158_sensor_app_release_files.sql`：单个事务，可重复执行。依赖 130、141，缺哪个会拒绝并写明。新加两个函数，都是插 USB 给盒子换程序时用，属主 `huahai_admin_data_rpc_owner`，只授 `huahai_admin_login`：
  - `admin_rpc.sensor_app_release_files(text)`：只读，取程序文件。
  - `admin_rpc.sensor_app_deployment_replace(uuid,text,bigint,text,text,uuid,interval)`：盒子离线（最后联系超过 6 小时）时，把卡住的上一次升级收尾成 `RECOVERY_REQUIRED`（原因 `REPLACED_BY_USB`），再登记这一次；盒子没离线照旧拒绝。
  - 为第二个函数给属主补一项列授权：更新 `iot.sensor_app_deployments` 的 `status`、`last_error`、`updated_at`。不建表，执行时不改数据，不动已有函数和历史契约。

**第 1 步：取文件**（照 30.1 第 1 步，目录 `/data/import/box-network-<日期>`），摘要和本机算的一致才继续：

```bash
git archive --format=tar <发布提交> sql/baseline/next/157_gateway_network_settings.sql \
  sql/baseline/next/rollback/157_gateway_network_settings_down.sql sql/baseline/next/158_sensor_app_release_files.sql \
  sql/baseline/next/rollback/158_sensor_app_release_files_down.sql \
  scripts/network_settings_keypair.py scripts/check_admin_startup.sh > box-network-<日期>.tar
```

**第 2 步：核对、备份、记契约。**

```bash
S=/data/import/box-network-<日期>
pgdb huahai_iot -Atc "SELECT to_regclass('farm.gateway_network_settings') IS NULL"      # t；是 f 说明 157 执行过，先查清
def158() { pgdb "$1" -Atc "SELECT p.oid::regprocedure, p.proowner::regrole, a.grantee::regrole, a.privilege_type
  FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
  WHERE p.pronamespace='admin_rpc'::regnamespace
    AND p.proname IN ('sensor_app_release_files','sensor_app_deployment_replace') ORDER BY 1, 3" </dev/null; }
def158 huahai_iot                                                                       # 没有输出＝158 还没执行过
B=/data/backups/huahai-box-network-$(date +%Y%m%d-%H%M%S)
install -d -m 0700 "$B" \
  && pgdump > "$B/huahai_iot-before-157.dump" \
  && pgtoc < "$B/huahai_iot-before-157.dump" > "$B/huahai_iot-before-157.toc" \
  && echo "备份可读：$(wc -l < "$B/huahai_iot-before-157.toc") 行目录"
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 第一列必须是 t，记下第二列
bash "$S/scripts/check_admin_startup.sh" huahai_iot                                     # 记下结果
```

把备份完整路径记进部署记录；一份备份管两个迁移。

**第 3 步：临时库演练**：照 30.1 第 3 步恢复备份到 `huahai_iot_restore_test`（不加 `--no-owner --no-acl`），把文件名换成 157、158 的，依次：执行 157、158，两个各再执行一遍，回退 158、157，再执行 157、158；契约前后相同，最后删掉这次自己建的临时库。没有打印“演练全部通过”就停。

**第 4 步：用户同意后在生产执行**：

```bash
( for f in 157_gateway_network_settings 158_sensor_app_release_files; do
    pgdb huahai_iot < "$S/sql/baseline/next/$f.sql" || exit 1
  done ) && echo 生产执行完成
pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和第 2 步完全相同
pgdb huahai_iot -Atc "SELECT has_function_privilege('huahai_camera_intake', 'farm.gateway_network_exchange(text,text,jsonb)', 'EXECUTE'),
  has_function_privilege('huahai_farm_runtime', 'farm.gateway_network_view(uuid)', 'EXECUTE'),
  has_table_privilege('huahai_camera_intake', 'farm.gateway_network_settings', 'SELECT')"       # t|t|f
def158 huahai_iot                       # 正好四行，都是 EXECUTE：两个函数各有属主 huahai_admin_data_rpc_owner 自己、huahai_admin_login
pgdb huahai_iot -Atc "SELECT string_agg(attname, ',' ORDER BY attname) FROM pg_attribute WHERE attrelid='iot.sensor_app_deployments'::regclass
  AND attnum>0 AND has_column_privilege('huahai_admin_data_rpc_owner', attrelid, attnum, 'UPDATE')"    # deployment_id,last_error,status,updated_at
bash "$S/scripts/check_admin_startup.sh" huahai_iot                                     # 和第 2 步一样
```

没有打印“生产执行完成”就停，先查清停在哪个：两个迁移各是一个事务，失败的那个整体回滚，前面做完的留着，可以从头再执行一次。锁等不到时换个没人操作的时候再执行一次。

### 38.2 核对运行环境有 `cryptography`（只读，在代码之前）

农事接口（读公钥）和收图服务（解密）都用它。它由文档识别那组依赖带进来（`documents` 组的 `pdfplumber`），2026-12-31 只读查过，线上共用环境已有 50.0.2。这次不改 `pyproject.toml`、`uv.lock`：这两个文件一变，发布脚本就拒绝发后端。

```bash
systemctl cat huahai-iot-admin huahai-camera-intake | grep '^ExecStart='        # 看两个服务用哪个环境；不是同一个就两个都核对
VPY=/opt/huahai-iot-platform/.venv/bin/python                                   # 换成上面实际的环境
for u in huahai-iot-admin huahai-camera-intake; do runuser -u "$u" -- "$VPY" -B -c '
import cryptography
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
assert int(cryptography.__version__.split(".")[0]) >= 44, cryptography.__version__
print("能用", cryptography.__version__)' || echo "$u：停"; done
```

两行都打印“能用”、版本不低于 44 才继续。导入不了或版本低就**停下来回报，不要当场装或升级**：这个环境是所有服务共用的，要另外定办法。

### 38.3 钥匙和环境文件

```bash
"$VPY" "$S/scripts/network_settings_keypair.py" \
  --private /etc/huahai-camera-intake/network-settings.key --public /etc/huahai-iot-admin/network-settings.pub
chown huahai-camera-intake:huahai-camera-intake /etc/huahai-camera-intake/network-settings.key
stat -c '%a %U %h %n' /etc/huahai-camera-intake/network-settings.key          # 600 huahai-camera-intake 1
runuser -u huahai-camera-intake -- test -r /etc/huahai-camera-intake/network-settings.key && echo 收图服务能读私钥
runuser -u huahai-iot-admin -- test -r /etc/huahai-iot-admin/network-settings.pub && echo 农事接口能读公钥
runuser -u huahai-iot-admin -- test -r /etc/huahai-camera-intake/network-settings.key || echo 农事接口读不到私钥   # 应打印这一句
```

- 脚本以 root 运行，私钥属主是 root，**一定要 `chown`**。收图服务要求私钥是普通文件（不能是链接）、属主是自己、别人没有任何权限；不符就不用，日志写 `SEAL_KEY_INVALID`。
- 目标文件已存在时脚本拒绝，不覆盖。不要 `cat` 私钥，不要传到别处，也不用备份：丢了就重新生成一对，还没换好的密码让用户重填。
- 两个环境文件各加一行，改前留 `.bak`：

| 文件 | 加的一行 |
|---|---|
| `/etc/huahai-camera-intake/camera-intake.env` | `HUAI_CAMERA_INTAKE_NETWORK_PRIVATE_KEY_FILE=/etc/huahai-camera-intake/network-settings.key` |
| `/etc/huahai-iot-admin/farm-api.env` | `HUAI_FARM_NETWORK_SETTINGS_PUBLIC_KEY_FILE=/etc/huahai-iot-admin/network-settings.pub` |

私钥只在收图服务启动时读一次，以后换钥匙要两边一起换，并重启 `huahai-camera-intake`。

### 38.4 nginx 两层

**只加下面这些，不要拿示例整份覆盖线上文件。** 每层改前备份，`nginx -t` 通过再 reload；先中继、后边缘。旧代码遇到新路径只回 404，先加没有影响。

1. 设备入口 1 个：示例里“盒子报联网状态、取联网设置（第38章）”下面那一段 `location`，加进两层 vhost，放在收图各段之后、`location /api/iot/control/ { return 404; }` 之前。只收 POST，请求体上限 4k，限流和 `camera-plan` 一样；回复里有 WiFi 密码，`access_log off` 和 `proxy_cache off` 不能漏。

   | 层 | 示例 | 转到 |
   |---|---|---|
   | 中继 | `deploy/farm/nginx-admin-relay-farm-vhost.conf.example` | `127.0.0.1:8097` |
   | 边缘 | `deploy/farm/nginx-admin-edge-farm-vhost.conf.example`（`<中继内网IP>` 换成现网值） | 中继 `18081` |

2. 农事 2 条：加进**边缘和中继两层** `nginx-farm-route-map` 的第一个 map `$huahai_farm_route_allowed`，照抄示例 `deploy/farm/nginx-farm-route-map.conf.example` 里“盒子联网方式”下面两行（`PUT …/collection/gateways/<UUID>/network-settings` 和 `POST …/network-settings/retries`）。

### 38.5 发布和核对

照本章开头的命令，先 `check`，再 `backend` 不带 `--yes` 看一遍，然后加 `--yes`。发后端时脚本会重启农事接口，收图服务是可选单元，由脚本切到新代码并重启（见 25.6）。**先看收图服务的日志，再用 `web` 发网页**：

```bash
systemctl is-active huahai-camera-intake huahai-iot-admin                       # 都是 active
journalctl -u huahai-camera-intake --since '-10 min' --no-pager | grep -E 'SEAL_|network settings purge failed|Traceback'      # 应无输出
```

| 日志里的原因码 | 意思 | 怎么办 |
|---|---|---|
| `SEAL_KEY_NOT_CONFIGURED` | 环境文件没有那一行 | 照 38.3 加上，重启收图服务 |
| `SEAL_KEY_INVALID` | 私钥读不了、属主或权限不对、内容不对 | 照 38.3 核对，重启收图服务 |
| `SEAL_LIBRARY_MISSING` | 运行环境里导入不了 `cryptography` | 照 38.2 核对，停下来回报，不要当场装 |
| `PASSWORD_UNREADABLE` | 平台没问题，是那一版密码解不开 | 盒子页会让用户重填；所有盒子都这样时，查公钥和私钥是不是一对 |

前三种出现时收图照常，带密码的设置给不了盒子，但**盒子页会显示盒子已取走**；修好并重启后盒子下次来取就会拿到，密文满 7 天则过期，要用户重填。

```bash
U=00000000-0000-4000-8000-000000000000; D=/api/iot/control/v1/devices/test-node-01/network-settings
curl -s -w ' %{http_code}\n' -X POST "http://127.0.0.1:8097$D"                  # 401，带 reason_code
curl -s -w ' %{http_code}\n' -X POST "https://<后台域名>$D"                      # 同上；404 说明漏了一层
curl -s -o /dev/null -w '%{http_code}\n' "https://<后台域名>$D"                  # 403：只收 POST
G="https://<后台域名>/api/iot/farm/v1/organizations/$U/collection/gateways/$U/network-settings"
curl -s -o /dev/null -w '%{http_code}\n' -X PUT "$G"                            # 401 或 403；404 说明漏了
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$G/retries"                   # 同上
```

网页发完：现有盒子页能打开，原来的“改 WiFi”照旧；基地页照片照常；用一台在用的盒子看读数还在上报。

### 38.6 每台要远程改网的盒子：先装上传专用钥匙

盒子报联网状态用的是收图那把“上传专用钥匙”，**没装相机的盒子也要装**。照 25.5 用 `scripts/camera_upload_key.py` 给它装一次，不用重启收图服务。没装时盒子来取一律回 403 `GATEWAY_NOT_IN_SERVICE`，盒子页也一直不会显示“支持”。

### 38.7 回退

先定走哪条路。**新功能有问题时，一般只退代码就够了。**

- **只退代码：直接退**，不用管在路上的设置。157、158 留着对旧代码没有影响，盒子继续用已经存好的设置。在路上的那几版会停在原处，重新发布后接着走；带密码的满 7 天后过期，要用户重填。退代码后每小时的清理也停了：满 7 天还没重新发布时，手工清一次密文，`pgdb huahai_iot -Atc "SELECT farm.gateway_network_purge()"`（只清满 7 天的，打印清了几台）。
- **还要退数据库：先处理在路上的设置，再退代码，最后退 158、157。** 次序不能反：代码退回后盒子报不了结果，在路上的设置不会自己结束，回退脚本会一直拒绝。只想撤 158 时，退完代码单独跑它的回退就行，不用管在路上的设置；已经顶掉的升级留着原样，用的是平台本来就有的状态，旧代码认得。

已经有盒子装了 2.5.0-ed2 时，两条路都会让它们报不上联网状态，退之前先告诉用户。

**退代码**（隔天才退时加 `--date <发布那天 YYYYMMDD>`）：

```bash
python3 scripts/release/deploy.py rollback web --name box-network-web          # 先 dry-run，再加 --yes
python3 scripts/release/deploy.py rollback backend --name box-network          # 同上；收图服务一起退
```

nginx 多出的 1 段和 2 条可以留着（没有代码接，回 404）；要撤就先边缘、后中继，`nginx -t` 通过再 reload。私钥、公钥和环境文件的两行留着不影响旧代码。

**还要退数据库**：

1. 看有没有在路上的：

   ```bash
   pgdb huahai_iot -c "SELECT g.node_id, n.gateway_id, n.version, n.status, n.via, n.updated_at, n.fetched_at
     FROM farm.gateway_network_settings n JOIN iot.gateways g USING (gateway_id) WHERE n.status IN ('PENDING','FETCHED')"
   ```

   - 盒子在线：先不退，等它报完结果（平时 10 分钟报一次），变成 `APPLIED` 或 `FAILED` 就行。期间请有权限的人别再保存。
   - 盒子长期离线、确认不要这一版：**用户同意后**，照上面查到的盒子和版本手工作废，一次一台，必须显示 `UPDATE 1`。`FETCHED` 的盒子可能已经取走、正在试，作废后平台就不知道它换没换成，先联系现场确认：

     ```bash
     pgdb huahai_iot -c "UPDATE farm.gateway_network_settings SET status='EXPIRED', reason_code=NULL,
       wifi_password_sealed=NULL, sealed_at=NULL, settled_at=clock_timestamp()
       WHERE gateway_id='<上面的 gateway_id>' AND version=<上面的 version> AND status IN ('PENDING','FETCHED')"
     ```

2. 照上面退代码。
3. 代码退回后，再查一次第 1 步，确认没有在路上的；照 38.1 第 2 步备份、记契约（文件名换成 `before-157-down`；新开的 shell 要重新设 `S`、定义 `def158`），然后：

   ```bash
   ( for f in 158_sensor_app_release_files 157_gateway_network_settings; do
       pgdb huahai_iot < "$S/sql/baseline/next/rollback/${f}_down.sql" || exit 1
     done ) && echo 回退执行完成
   def158 huahai_iot                    # 没有输出
   pgdb huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"   # 和刚记下的完全相同
   ```

   还有在路上的设置时 157 的脚本会拒绝（158 这时已经退掉，不影响），写明是哪台盒子，什么都没删，回到第 1 步处理。联网记录会一起删掉，要留就靠备份。

## 39. 改了联网方式，盒子约 1 分钟内来取（迁移 159，2027-01-01 已上线；盒子 2.5.1-ed2 已登记，未装）

盒子每 30 秒报到一次。下发服务收到报到后，问一句“有没有刚存、还没取走的联网设置”，有就在盒子原来就订阅的 `desired` 主题回一句固定的 `HH-NETWORK-REFRESH-v1`，盒子随即用原来那条签名连接来取。**这句里没有设置、没有密码，也不签名**：假的只会让盒子早问一次，盒子两次请求至少隔 20 秒，上次没问成就隔 3 分钟，正在试新程序或换凭据时不理会。只发给报到时带 `network_refresh_v1` 的盒子；旧程序照旧每 10 分钟来取。存了 10 分钟还没取走就不再催。

属 **L2**（有迁移）。不改 nginx、不改环境文件，不动已有数据。

**2027-01-01 已上线**（PR #73，main `1ba95e20`）：第 1–4 步都做了，release `farm-20270101-box-refresh`，下发服务也换到了这个目录，**这个目录以后不能删**。第 5 步等现场盒子升级后再核对。演练要恢复约 1 GB 的备份，前后约 20 分钟，SSH 断线会跟着中断，要用 `systemd-run` 在服务器后台跑。

1. 备份、临时库演练、执行 `sql/baseline/next/159_gateway_network_waiting.sql`，做法照 38.1。依赖 157。
2. 核对：`pgdb huahai_iot -Atc "SELECT has_function_privilege('huahai_config_dispatch','service_rpc.gateway_network_waiting(text)','EXECUTE'), has_function_privilege('huahai_farm_runtime','service_rpc.gateway_network_waiting(text)','EXECUTE')"` 应是 `t|f`。
3. 发后端，再发网页（只改一句文字）。**发布脚本不换下发服务 `huahai-config-dispatch`**：照 30.2 第 1–4 步的办法另加一份 drop-in，把它的 `WorkingDirectory` 和 `PYTHONPATH` 换到这次的发布目录，再重启。不换，通知就不会发。环境文件不动，`HUAI_CAMERA_PTZ_ENABLED=true` 保留（2026-12-31 用户同意打开，并要求一直开着）。
4. 打包并登记 2.5.1-ed2，在盒子页点“升级到 2.5.1-ed2”。
5. 核对：在盒子页改一次联网方式，1 分钟左右 `farm.gateway_network_settings.fetched_at` 有值。

次序反了也不会坏：没有迁移时下发服务记一条 `Network settings notice skipped`，别的照常。

回退：删掉第 3 步给下发服务加的 drop-in，`systemctl daemon-reload` 后重启它；要清干净再跑 `sql/baseline/next/rollback/159_gateway_network_waiting_down.sql`。没有数据要处理，盒子回到每 10 分钟自己来取。

## 40. 自己定拍照时间、“马上拍一次”（迁移 160；盒子 2.5.2-ed2）

> **2027-01-01 已上线**：迁移 160、后端、下发服务、网页都已换好，2.5.2-ed2 已登记。2027-01-02 13:06 第一台现场盒子升到 2.5.2-ed2，用时约 2 分 16 秒；当天 13:20（非整点）那轮 4 张都收到。“马上拍一次”、真球机调整还没试。
> 迁移前备份 `/data/backups/huahai-camera-times-20270101-160834/`；下发服务退回：删掉 `…-camera-times-20270101.conf`，`systemctl daemon-reload`，重启 `huahai-config-dispatch`。
> 在 Mac 上打包上传时用 `COPYFILE_DISABLE=1 tar --no-xattrs …`，否则会夹带 `._` 文件，登记预检报 `APP_COMMISSIONING_FAILED`。

设计：[ORCHARD_CAMERA_CUSTOM_TIMES_DESIGN_20270101.md](plans/ORCHARD_CAMERA_CUSTOM_TIMES_DESIGN_20270101.md)。属 **L2**（有迁移，改下发服务和盒子程序）。不改 nginx、不改环境文件。

1. 备份、临时库演练、执行 `sql/baseline/next/160_camera_custom_times.sql`，做法照 38.1。依赖 121、149、150。执行后核对 `farm.camera_schedules` 每行的 `capture_minutes` 等于原来的 `capture_hours` 乘 60。旧后端在新库上照常能用。
2. 发后端；下发服务照第 39 章第 3 步另加 drop-in 换到新发布目录。**先后端，再网页。**
3. 发网页。
4. 打包并登记 2.5.2-ed2，和用户约好时间再升级盒子。没升级前：整点照旧拍，网页不能加非整点时间，“马上拍一次”是灰的。
5. 核对：点“马上拍一次”，约 1 分钟内开始拍；加一个非整点时间，到点有照片。

回退：先退网页，再退后端和下发服务；数据库不用动。盒子要退回旧程序时，先把非整点时间改回整点，不然那几次不拍。真要退数据库用 `sql/baseline/next/rollback/160_camera_custom_times_down.sql`，有非整点时间或“马上拍一次”的记录时它会拒绝。

## 41. 每天日出、日落自动拍照（迁移 161，2027-01-02 已上线）

> 迁移前备份 `/data/backups/huahai-sun-times-20270102-133717/`。白天备份约 17 分钟、恢复到临时库约 25 分钟，要提前算进去。上线时两个开关都是关的，真盒子按日出日落拍还没试。

属 **L2**（有迁移）。不改 nginx、环境文件、下发服务和盒子程序；盒子要 2.5.2-ed2 起。

1. 备份、临时库演练、执行 `sql/baseline/next/161_camera_sun_times.sql`，做法照 38.1。依赖 160。给 `farm.camera_schedules` 加 `at_sunrise`、`at_sunset`，默认关，原来的拍照时间不变。旧后端在新库上照常能用。
2. 发后端，再发网页。
3. 核对：拍照计划里出现“每天自动”，日出、日落旁边是当天的时刻；打开后约 10 分钟内盒子取到新清单，到点有照片。

时刻按基地经纬度每天算，四舍五入到 5 分钟，误差约 2 分钟。离手动时间不到 10 分钟时只拍手动的。盒子隔夜断网时照上次取到的时刻拍。基地没填位置时不能打开。

回退：先退网页，再退后端。**只退后端、不退数据库时，已经打开的日出日落盒子还会照拍**，要停就先在后台关掉。真要退数据库用 `sql/baseline/next/rollback/161_camera_sun_times_down.sql`，有盒子只开了日出日落、没有手动时间时它会拒绝。
