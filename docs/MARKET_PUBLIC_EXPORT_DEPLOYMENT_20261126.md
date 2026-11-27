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

独立监听 `172.17.228.115:18082`，**不与现有 18081 内网中继共用监听**（共用时 Host 不匹配的请求可能落到本站，把后台 API 转发打成 404）。

1. 阿里云安全组和服务器防火墙：放行 `172.17.228.114 → 172.17.228.115:18082/tcp`，**只放行这一个来源**，不对公网开放。
2. 放入配置并重载：

   ```bash
   sudo install -m 0644 deploy/farm/nginx-market-live-vhost.conf.example /etc/nginx/conf.d/huahai-market-live.conf
   sudo nginx -t && sudo systemctl reload nginx
   ```

3. 验证（在官网服务器 172.17.228.114 上；官网取回脚本带 Host 头也不影响）：

   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' http://172.17.228.115:18082/market-live/v1/index.json   # 200
   curl -s -o /dev/null -w '%{http_code}\n' http://172.17.228.115:18082/market-live/v1/x.json       # 404
   ```

   从其他机器访问应被拒（403 或连不上）。再确认现有 18081 内网中继的后台 API 转发照常。

## 7. 运行须知

- 读数取舍（用户已定）：不看校准状态；只导出设备来源读数；质量 `BAD`、`MISSING` 不导出，`GOOD`、`SUSPECT`、空都导出。读数时间比现在晚 5 分钟以上的丢弃。
- 系统里通道单位与登记单位不一致时，该项显示空读数并记一行日志，曲线里也不放这些点；核对后重新登记。
- **更换盒子或探头后**，登记的“盒子 + 通道”不再上报，网页上该项显示“暂无读数”，需要按新通道重新登记读数。
- 取消公开一口塘：`enabled` 改成 `false`（或删行），下一轮它的曲线文件会被删除。
- **停止公开全部数据**：`systemctl disable --now huahai-farm-market-export` 并清空 `/var/lib/huahai-market-public/v1/`。

## 8. 回退

```bash
sudo systemctl disable --now huahai-farm-market-export
sudo rm /etc/nginx/conf.d/huahai-market-live.conf && sudo nginx -t && sudo systemctl reload nginx
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/rollback/060_market_public_export_down.sql   # 登记内容随之删除，需要时先导出
```
