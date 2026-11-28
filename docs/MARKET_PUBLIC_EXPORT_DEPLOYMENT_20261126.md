# 农贸市场公开数据导出：部署、登记与回退（2026-11-26）

本文件只写步骤；**服务器上的每一步都要用户放行后才执行**。本期代码只在本地完成和验证，未部署。

- 设计：爱买买仓库 `docs/superpowers/specs/2026-11-26-huahai-market-live-environment-design.md`
- 输出格式：爱买买仓库 `docs/superpowers/plans/2026-11-26-huahai-market-live-site.md` 的“数据契约 v1”
- 实施计划：[plans/MARKET_PUBLIC_EXPORT_PLAN_20261126.md](plans/MARKET_PUBLIC_EXPORT_PLAN_20261126.md)

## 1. 改了什么

| 内容 | 位置 |
|---|---|
| 迁移 060：三张公开登记表 + 只读函数 `farm.market_public_registry()` | `sql/baseline/next/060_market_public_export.sql` |
| 回退 060 | `sql/baseline/next/rollback/060_market_public_export_down.sql` |
| 导出进程 | `src/huahai_iot_farm/market_export.py`（`python -m huahai_iot_farm.market_export`） |
| 服务单元 / 环境文件 / 内网只读站点 / 登记样例 | `deploy/farm/huahai-farm-market-export.service.example`、`farm-market-export.env.example`、`nginx-market-live-vhost.conf.example`、`market-public-register.sql.example` |

迁移只加表和函数，不改现有函数、表、授权、任务与 nginx 配置，不涉及历史投影函数指纹契约。导出进程只读，不写业务表、不调用外部服务。

**部署不冲突**：IoT 服务器代码按一个提交整目录部署。上线前先确认线上当时的提交，基于“线上提交 + 本分支”的合并结果部署，不得冲掉锦鲤通道已上线的代码。合并时若 060 已被占用，顺延编号并同步改本文。

## 2. 迁移 060

先在备份恢复出的临时库上试跑（同 `DEPLOYMENT.md` 里 `next/005` 的写法），再在生产执行：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot_restore_test \
  -f sql/baseline/next/060_market_public_export.sql

PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/060_market_public_export.sql
```

060 可重复执行。函数属主 `huahai_owner`（生产为安装超级用户，不受行级权限约束），函数内全部按当前会话公司过滤；运行角色对三张表没有任何权限，只能调用这个函数，且只有系统任务身份调得通。

## 3. 输出目录

```bash
sudo install -d -o huahai-iot-admin -g huahai-iot-admin -m 0755 /var/lib/huahai-market-public/v1
```

导出进程以 `huahai-iot-admin` 运行（单元里 `UMask=0077`，程序对每份文件显式 `chmod 0644`，nginx 才读得到）。

## 4. 登记公开的塘（每一步给用户过目）

先按第 5 节放好环境文件 `/etc/huahai-iot-admin/farm-market-export.env`（填公司编号），单元暂不启动。

下面用 `market-export` 代指“以服务用户、带单元同样的环境文件运行导出进程”：

```bash
market-export() {
  sudo -u huahai-iot-admin bash -c 'set -a; . /etc/huahai-iot-admin/farm-common.env; \
    . /etc/huahai-iot-admin/farm-market-export.env; set +a; cd /opt/huahai-iot-platform; \
    exec .venv/bin/python -m huahai_iot_farm.market_export --company-id "$HUAI_MARKET_COMPANY_ID" \
      --output-dir /var/lib/huahai-market-public/v1 --interval-seconds 300 "$@"' market-export "$@"
}
```

1. 列出这口塘当前所有读数（内部清单，只给登记人看，不公开）：`market-export --candidates <塘的系统编号>`

2. 拟公开清单：每路读数重新拟公开标签（不得照抄现场填写的探头名称，不写员工姓名、设备序列号），**交给用户过目**。
3. 用户确认后，属主按 `deploy/farm/market-public-register.sql.example` 填好占位符执行登记 SQL（一个事务）。

   **长度上限**（数据契约 v1）：公司名、基地名、公开塘名 1–60 字；省 / 市 / 区县各 0–30 字；面积单位 0–10 字；公开标签 1–40 字；指标名称 1–20 字；单位 0–12 字。地址超过 120 字会被截断（不加省略号）；其余超长会让整轮导出失败，登记时就要改公开名。登记后执行自检查询（与样例文件末尾相同），应返回 0 行；有行就给 `base_name` 填不超过 60 字的公开名，公司名超长则设 `HUAI_MARKET_COMPANY_NAME`：

   ```sql
   SELECT b.base_code, p.pond_code,
          char_length(o.name) AS 公司名字数, char_length(coalesce(b.base_name, s.name)) AS 基地名字数,
          char_length(coalesce(s.province, '')) AS 省字数, char_length(coalesce(s.city, '')) AS 市字数,
          char_length(coalesce(s.district, '')) AS 区县字数, char_length(coalesce(u.area_unit, '')) AS 面积单位字数
   FROM farm.market_public_bases b
   JOIN iot.organizations o ON o.organization_id = b.organization_id
   JOIN iot.stations s ON s.organization_id = b.organization_id AND s.station_id = b.station_id
   LEFT JOIN farm.market_public_ponds p ON p.organization_id = b.organization_id AND p.station_id = b.station_id
   LEFT JOIN farm.production_units u ON u.organization_id = p.organization_id AND u.unit_id = p.unit_id
   WHERE char_length(o.name) > 60 OR char_length(coalesce(b.base_name, s.name)) > 60
      OR char_length(coalesce(s.province, '')) > 30 OR char_length(coalesce(s.city, '')) > 30
      OR char_length(coalesce(s.district, '')) > 30 OR char_length(coalesce(u.area_unit, '')) > 10;
   ```
4. 预览最终公开内容（导出到临时目录后打印 `index.json`，不碰输出目录），**再给用户看一遍**：`market-export --execute --print`

**本期登记**：阳江永兴基地（基地代号 `yx`）的测试1塘，公开名“永兴 0 号塘”，塘代号 `yx-00`。

## 5. 安装单元并启动

```bash
sudo install -m 0644 deploy/farm/huahai-farm-market-export.service.example \
  /etc/systemd/system/huahai-farm-market-export.service
sudo install -m 0600 -o huahai-iot-admin -g huahai-iot-admin deploy/farm/farm-market-export.env.example \
  /etc/huahai-iot-admin/farm-market-export.env   # 然后填真实公司编号，可选对外公司名
sudo systemctl daemon-reload
market-export   # 只检查（服务、任务身份、输出目录），不写文件
sudo systemctl enable --now huahai-farm-market-export.service
```

**首轮要读满 30 天曲线，可能跑几分钟**（本机每路读数约 5–10 秒）；之后每轮只补新出现的段，每天 UTC 零点后的第一轮整体重读一次（把断网后补传的旧数据补进曲线）。单轮失败只记日志（不含异常原文），旧文件原样保留，下一轮再试。

## 6. nginx 内网只读站点

复用现有内网中继的监听 `172.17.228.115:18081`（2026-11-28 实测：阿里云安全组只放行了 18081，新开 18082 从官网服务器连不上），靠专用 `server_name market-live.internal` 区分。**安装名必须是 `huahai-market-live.conf`**（排在 `huahai-iot-admin-relay.conf` 后面，原中继仍是默认站点），**本站永远不得加 `default_server`**，否则会把后台 API 转发打成 404。

1. 无需改安全组。
2. 放入配置并重载：

   ```bash
   sudo install -m 0644 deploy/farm/nginx-market-live-vhost.conf.example /etc/nginx/conf.d/huahai-market-live.conf
   sudo nginx -t && sudo systemctl reload nginx
   ```

3. 验证（在官网服务器 172.17.228.114 上；官网取回脚本带 Host 头也不影响）：

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: market-live.internal' http://172.17.228.115:18081/market-live/v1/index.json   # 200
   curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: market-live.internal' http://172.17.228.115:18081/market-live/v1/x.json       # 404
   ```

   从其他机器访问应被拒（403 或连不上）。再用不带该 Host 的请求确认现有 18081 内网中继的后台 API 转发照常（响应与装本站之前一致）。

## 7. 运行须知

- 读数取舍（用户已定）：不看校准状态；只导出设备来源读数；质量 `BAD`、`MISSING` 不导出，`GOOD`、`SUSPECT`、空都导出。读数时间比现在晚 5 分钟以上的丢弃。
- 系统里通道单位与登记单位不一致时，该项显示空读数并记一行日志，曲线里也不放这些点；核对后重新登记。
- **更换盒子或探头后**，登记的“盒子 + 通道”不再上报，网页上该项显示“暂无读数”，需要按新通道重新登记读数。
- 取消公开一口塘：`enabled` 改成 `false`（或删行），下一轮它的曲线文件会被删除。
- 一口塘出错（如写文件失败）只记日志，其余塘照常；取消公开的文件删除只依赖登记结果。单段曲线查询失败只跳过那一段，同一通道在一段内有多个历史来源时对半拆开重试。
- 导出进程在内存里记每项读数已扫到的位置（进程内水位），重启后从上一份文件续读；登记的盒子 / 通道 / 指标 / 单位一改，该项整条重读。
- 授权：若以后重跑 `001_farm.sql` 一类的批量授权脚本，要重新执行 060 里的 `REVOKE`，并用 `SELECT has_table_privilege('huahai_farm_runtime', 'farm.market_public_ponds', 'SELECT');`（三张表各查一次）核对结果为 `f`。
- `farm.overview_iot` 读取时如果公司的未处理预警超过 10 万条会直接报错，导致整轮导出失败（旧文件原样保留）。
- 读数不做物理范围检查（用户定的取舍）：设备上报的错误码只要质量不是 `BAD` / `MISSING`，就会照常公开。
- **停止公开全部数据**：`systemctl disable --now huahai-farm-market-export` 并清空 `/var/lib/huahai-market-public/v1/`。

## 8. 回退

```bash
sudo systemctl disable --now huahai-farm-market-export
sudo rm /etc/nginx/conf.d/huahai-market-live.conf && sudo nginx -t && sudo systemctl reload nginx
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/rollback/060_market_public_export_down.sql   # 登记内容随之删除，需要时先导出
```

## 9. 2026-11-28 实际上线记录

- 线上其他服务仍跑锦鲤 e6e5505 的 release；本服务单独用 release `/opt/huahai-iot-releases/farm-20261128-market/platform`（= e6e5505 + 本分支，`RELEASE-SHA.txt` 记录提交），venv 沿用 `/opt/huahai-iot-releases/farm-20261107/.venv`，`PYTHONPATH` 写在 `/data/import/farm-20261107/market-20261128/api.env`（与其他 release 同模式）。安装包原件同目录 `release-slim.tgz`。
- 单元文件由第 5 节样例改三处后安装：`WorkingDirectory` 改为上面的 release 目录、追加 `EnvironmentFile=…/market-20261128/api.env`、`ExecStart` 的 python 改为上面的 venv。
- 迁移 060 已在生产执行；`huahai_farm_runtime` 对三张表无权限、对 `farm.market_public_registry()` 和 `farm.koi_unit_telemetry(…)` 有 EXECUTE（均已核对）。
- 登记：华海农科（平台）公司 `00000000-…-0001`，基地代号 `yx`（公开名“阳江永兴基地”），测试1塘 → `yx-00`“永兴 0 号塘”，公开 6 路水质：水温 ℃、溶解氧 mg/L、pH 值（单位留空，系统单位“—”）、盐度 ppm、电导率 μS/cm、溶解性总固体 ppm。土壤 / 气象通道不公开。环境文件设 `HUAI_MARKET_COMPANY_NAME=华海农科`。
- 内网只读站点走 18081 + `Host: market-live.internal`（安全组未放行 18082）；装后 `nginx -T` 确认原中继 server 块排在前面，并用不带 Host 的请求比对后台 API 转发响应与装前一致。
- 手动运行导出（登记 / 预览）：`sudo runuser -u huahai-iot-admin -- /usr/local/sbin/huahai-market-export-run --candidates <塘编号>` 或 `--execute --print`。
- 曲线改走 045 的 `farm.koi_unit_telemetry`：生产实测原函数读一天一路 26 秒，新函数 0.5 秒，结果逐字节相同。
