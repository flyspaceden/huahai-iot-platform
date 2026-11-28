# AI 水质分析：迁移 061、分析进程的部署与回退（2026-11-28）

本文件只写步骤；**服务器上的每一步都要用户放行后才执行**。本期代码只在本地完成和验证，未部署。

- 设计：[AI_WATER_ANALYSIS_DESIGN_20261128.md](AI_WATER_ANALYSIS_DESIGN_20261128.md)（推算方法第 5 节，分析进程第 6.4 节，上线顺序第 8 节）
- 实施计划：[plans/AI_WATER_ANALYSIS_PLAN_20261128.md](plans/AI_WATER_ANALYSIS_PLAN_20261128.md)

## 1. 改了什么

| 内容 | 位置 |
|---|---|
| 迁移 061：每塘最新分析表 `farm.pond_water_analysis` + 读写函数 | `sql/baseline/next/061_pond_water_analysis.sql` |
| 回退 061 | `sql/baseline/next/rollback/061_pond_water_analysis_down.sql` |
| 推算模型（纯函数） | `src/huahai_iot_farm/water_analysis_model.py` |
| 分析进程 | `src/huahai_iot_farm/water_analysis.py`（`python -m huahai_iot_farm.water_analysis`） |
| 服务单元 / 环境文件样例 | `deploy/farm/huahai-farm-water-analysis.service.example`、`deploy/farm/farm-water-analysis.env.example` |

迁移只加表和函数，不改现有函数、表、授权、任务与 nginx 配置，不涉及历史投影函数指纹契约。分析进程以系统任务身份运行：只读最新读数和 `farm.koi_unit_telemetry` 曲线，只写 `farm.pond_water_analysis`（经 `farm.pond_water_analysis_store` / `_clear`）。**AI 分析值不写遥测、不占用指标码 41207/41208、不进入预警或通知**；进程不写任何文件、不调用外部服务。

## 2. 上线前

1. **先确认线上当时的提交并合并**：IoT 服务器代码按一个提交整目录部署。基于“线上提交 + 本分支”的合并结果部署，不得冲掉锦鲤通道、农贸市场导出等已上线的代码。合并时若 061 已被占用，顺延编号并同步改本文。
2. **通知锦鲤会话与病原知识库会话**：本期要部署新代码、执行迁移 061，并新增一个系统单元，请它们确认没有同时在部署或占用 061 编号。

## 3. 上线顺序（硬顺序，每一步都要用户放行）

下面五步**只能按这个顺序**做，前一步没完成、没核对就不做下一步。原因写在每一步里。（设计稿第 8 节的总顺序在物联网这边细化为下列步骤。）

### 第①步：官网先部署能接受 `analysis` 的 `fetch_live.py`

官网取回脚本对每层键做集合相等判断，多一个键就整份拒收。导出一旦带上 `analysis`，旧脚本会拒收整份数据、官网停在旧数据上。所以**必须最先**部署新脚本（有没有 `analysis` 都接受），并确认它仍在正常接收当前（不带 `analysis` 的）`index.json`。

### 第②步：执行迁移 061（在新代码之前）

先在备份恢复出的临时库上试跑（同 `DEPLOYMENT.md` 里 `next/005` 的写法），再在生产执行：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot_restore_test \
  -f sql/baseline/next/061_pond_water_analysis.sql

PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/061_pond_water_analysis.sql
```

061 可重复执行。执行后核对：

```sql
-- 读函数属主 huahai_owner 必须是超级用户：大屏账号读分析要经 can_read_unit → current_screen_account_stations，
-- 后者的 EXECUTE 没授给 huahai_owner，靠超级用户身份才能调用
SELECT rolsuper FROM pg_roles WHERE rolname = 'huahai_owner';                                              -- t
-- 运行角色对表没有任何权限、对函数有 EXECUTE
SELECT has_table_privilege('huahai_farm_runtime', 'farm.pond_water_analysis', 'SELECT');                      -- f
SELECT has_function_privilege('huahai_farm_runtime', 'farm.pond_water_analysis_units()', 'EXECUTE');          -- t
SELECT has_function_privilege('huahai_farm_runtime',
       'farm.pond_water_analysis_store(uuid, text, integer, jsonb)', 'EXECUTE');                               -- t
SELECT has_function_privilege('huahai_farm_runtime', 'farm.pond_water_analysis_clear(uuid)', 'EXECUTE');      -- t
SELECT has_function_privilege('huahai_farm_runtime', 'farm.pond_water_analysis_read(uuid)', 'EXECUTE');       -- t
```

`rolsuper` 不是 `t` 就停下，不继续部署（大屏账号看塘口页会报权限错）。

若以后重跑 `001_farm.sql` 一类的批量授权脚本，要重新执行 061 里的 `REVOKE`，并用第二条查询核对结果为 `f`。

### 第③步：合并线上当时的提交后整目录部署新代码，重启农事 API 与导出

**061 必须在新代码之前**：新代码的大屏塘口快照（开着 metrics 模块时）和小程序新接口 `GET …/units/{unit_id}/water-analysis` 都会调 `farm.pond_water_analysis_read`，函数不存在会直接 500（大屏塘口页整页报错）。

部署方式同线上当时的做法（整目录、按一个提交）；nginx 路由白名单按 `deploy/farm/nginx-farm-route-map.conf.example` 补上 `water-analysis`。然后：

```bash
sudo systemctl restart huahai-iot-admin huahai-farm-market-export
```

冒烟（此时分析单元还没装，表是空的，各处应显示“没有分析”而不是报错）：

1. 打开大屏某基地，选一口塘，塘口页正常显示（没有 AI 水质分析面板）。
2. 用该基地的**大屏账号**登录电脑再看一次同一塘口页，正常。
3. 确认官网仍在接收导出的 `index.json`（取回脚本日志无拒收；导出此时还没有 `analysis`）。

### 第④步：分析单元先只打印给用户过目，再启动

**第①步必须在此之前**：分析单元一写入分析行，导出下一轮就会带上 `analysis`；官网若还是旧脚本会整份拒收。

**只为华海农科（平台）起一个单元**：公司编号 `00000000-0000-0000-0000-000000000001`。不为其他公司另起单元。

```bash
sudo install -m 0644 deploy/farm/huahai-farm-water-analysis.service.example \
  /etc/systemd/system/huahai-farm-water-analysis.service
sudo install -m 0600 -o huahai-iot-admin -g huahai-iot-admin deploy/farm/farm-water-analysis.env.example \
  /etc/huahai-iot-admin/farm-water-analysis.env
# 编辑环境文件：HUAI_WATER_ANALYSIS_COMPANY_ID 填上面的平台公司编号；间隔保持 600 秒
sudo systemctl daemon-reload
```

若线上沿用独立 release 目录（同农贸市场导出的 2026-11-28 上线记录），单元文件里的 `WorkingDirectory`、`ExecStart` 的 python 路径、额外的 `EnvironmentFile` 按当时的 release 改，改法与 `huahai-farm-market-export.service` 一致。

单元里 `ProtectSystem=strict`，没有 `ReadWritePaths`，也不声明 `StateDirectory` / `LogsDirectory`：本进程不写文件，结果只写数据库，日志走 journal。

下面用 `water-analysis` 代指“以服务用户、带单元同样的环境文件运行分析进程”：

```bash
water-analysis() {
  sudo -u huahai-iot-admin bash -c 'set -a; . /etc/huahai-iot-admin/farm-common.env; \
    . /etc/huahai-iot-admin/farm-water-analysis.env; set +a; cd /opt/huahai-iot-platform; \
    exec .venv/bin/python -m huahai_iot_farm.water_analysis --company-id "$HUAI_WATER_ANALYSIS_COMPANY_ID" \
      --interval-seconds 600 "$@"' water-analysis "$@"
}
```

1. 只检查（服务配置、系统任务身份），不分析不写：`water-analysis`
2. 只计算一轮、**不写表**，把每口塘的结果按行打印为 JSON（`analysis` 为 `null` 表示本塘不适用），**交给用户过目**：
   `water-analysis --execute --once --print`（带 `--print` 时只打印，`--execute` 只是放行计算）
3. 用户确认后启动常驻单元：

   ```bash
   sudo systemctl enable --now huahai-farm-water-analysis.service
   journalctl -u huahai-farm-water-analysis -n 50 --no-pager
   ```

   启动后核对表里的行（只看状态和时间，不必展开内容）：

   ```sql
   SELECT unit_id, status, method_version, computed_at FROM farm.pond_water_analysis ORDER BY unit_id;
   ```

### 第⑤步：再看一轮导出与官网

等导出跑过一轮（分析单元写行之后）：确认导出的 `index.json` 里已登记且可分析的塘带上 `analysis`，官网取回脚本照常接收（日志无拒收），农贸市场网页显示正常；大屏塘口页出现 AI 水质分析面板（水温、pH、溶氧都已发布到该塘大屏时才显示）。

## 4. 运行须知

- 每 10 分钟一轮：先取本公司在用的塘和六个指标（41201 水温、41202 pH、41206 溶氧、41207 氨氮、41208 亚硝酸盐、41210 盐度）的最新读数；缺水温 / pH / 溶氧任一通道，或同时有氨氮和亚硝酸盐探头的塘不分析（表里删行）；其余塘读最近 144 小时曲线、推算后写入一行（`OK` 或 `NO_DATA`）。
- 读数取舍同农贸市场导出：只用设备来源；质量 `BAD`、`MISSING` 不用。当前值观测时间距现在超过 30 分钟视为过期（盐度过期按 0 处理）。盐度按通道单位换算成 ppm：ppm、mg/L 原样，‰、PSU、g/L 乘 1000；单位为空或其他单位按 0 处理。
- 每口塘各用短事务；单口塘失败只记一行日志（塘编号和异常类型名，不含异常原文），旧结果原样保留，其余塘照常。收到停止信号在两口塘之间退出。
- 曲线在进程内缓存：同一通道、同一 UTC 日期内每轮只补读尾部；换通道或过 UTC 零点整段重读（把补传的旧数据补进来）；重启后首轮整段重读。
- 进程停了以后，读取方把 `computed_at` 超过 30 分钟的行当 `NO_DATA`，不会一直显示旧结果。
- 测试1塘的探头自 2026-11-28 02:39 起没有上报，上线后会一直是“暂无分析”，直到探头恢复。

## 5. 回退

```bash
sudo systemctl disable --now huahai-farm-water-analysis
sudo rm /etc/systemd/system/huahai-farm-water-analysis.service /etc/huahai-iot-admin/farm-water-analysis.env
sudo systemctl daemon-reload
# 只有在大屏、导出等读取方也已回退或不再读这张表时，才回退迁移：
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/rollback/061_pond_water_analysis_down.sql   # 分析结果随之删除，可由分析进程重新算出
```

只停单元不回退迁移时，表里的旧行会因 `computed_at` 过期被读取方当作 `NO_DATA`；需要立即清空可在停单元后执行 `DELETE FROM farm.pond_water_analysis;`（属主执行）。
