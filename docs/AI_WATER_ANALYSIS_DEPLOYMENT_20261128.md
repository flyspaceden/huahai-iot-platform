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
3. 上线顺序按设计稿第 8 节：官网服务器先部署能接受 `analysis` 的 `fetch_live.py`，再按“迁移 061 → 分析进程 → 大屏后端与前端 → 导出带 `analysis`”推进；本文件只覆盖其中“迁移 061 → 分析进程”两步。每一步都要用户放行。

## 3. 迁移 061

先在备份恢复出的临时库上试跑（同 `DEPLOYMENT.md` 里 `next/005` 的写法），再在生产执行：

```bash
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot_restore_test \
  -f sql/baseline/next/061_pond_water_analysis.sql

PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/061_pond_water_analysis.sql
```

061 可重复执行。执行后核对运行角色对表没有任何权限、对函数有 EXECUTE：

```sql
SELECT has_table_privilege('huahai_farm_runtime', 'farm.pond_water_analysis', 'SELECT');                      -- f
SELECT has_function_privilege('huahai_farm_runtime', 'farm.pond_water_analysis_units()', 'EXECUTE');          -- t
SELECT has_function_privilege('huahai_farm_runtime',
       'farm.pond_water_analysis_store(uuid, text, integer, jsonb)', 'EXECUTE');                               -- t
SELECT has_function_privilege('huahai_farm_runtime', 'farm.pond_water_analysis_clear(uuid)', 'EXECUTE');      -- t
SELECT has_function_privilege('huahai_farm_runtime', 'farm.pond_water_analysis_read(uuid)', 'EXECUTE');       -- t
```

若以后重跑 `001_farm.sql` 一类的批量授权脚本，要重新执行 061 里的 `REVOKE`，并用第一条查询核对结果为 `f`。

## 4. 安装单元与环境文件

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

## 5. 手动跑一次（每一步给用户过目）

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
2. 只计算一轮、不写表，把每口塘的结果按行打印为 JSON（`analysis` 为 `null` 表示本塘不适用），**交给用户过目**：
   `water-analysis --execute --once --print`
3. 用户确认后启动常驻单元：

   ```bash
   sudo systemctl enable --now huahai-farm-water-analysis.service
   journalctl -u huahai-farm-water-analysis -n 50 --no-pager
   ```

   启动后核对表里的行（只看状态和时间，不必展开内容）：

   ```sql
   SELECT unit_id, status, method_version, computed_at FROM farm.pond_water_analysis ORDER BY unit_id;
   ```

## 6. 运行须知

- 每 10 分钟一轮：先取本公司在用的塘和六个指标（41201 水温、41202 pH、41206 溶氧、41207 氨氮、41208 亚硝酸盐、41210 盐度）的最新读数；缺水温 / pH / 溶氧任一通道，或同时有氨氮和亚硝酸盐探头的塘不分析（表里删行）；其余塘读最近 144 小时曲线、推算后写入一行（`OK` 或 `NO_DATA`）。
- 读数取舍同农贸市场导出：只用设备来源；质量 `BAD`、`MISSING` 不用。当前值观测时间距现在超过 30 分钟视为过期（盐度过期按 0 处理）。盐度按通道单位换算成 ppm：ppm、mg/L 原样，‰、PSU、g/L 乘 1000；单位为空或其他单位按 0 处理。
- 每口塘各用短事务；单口塘失败只记一行日志（塘编号和异常类型名，不含异常原文），旧结果原样保留，其余塘照常。收到停止信号在两口塘之间退出。
- 曲线在进程内缓存：同一通道、同一 UTC 日期内每轮只补读尾部；换通道或过 UTC 零点整段重读（把补传的旧数据补进来）；重启后首轮整段重读。
- 进程停了以后，读取方把 `computed_at` 超过 30 分钟的行当 `NO_DATA`，不会一直显示旧结果。
- 测试1塘的探头自 2026-11-28 02:39 起没有上报，上线后会一直是“暂无分析”，直到探头恢复。

## 7. 回退

```bash
sudo systemctl disable --now huahai-farm-water-analysis
sudo rm /etc/systemd/system/huahai-farm-water-analysis.service /etc/huahai-iot-admin/farm-water-analysis.env
sudo systemctl daemon-reload
# 只有在大屏、导出等读取方也已回退或不再读这张表时，才回退迁移：
PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot \
  -f sql/baseline/next/rollback/061_pond_water_analysis_down.sql   # 分析结果随之删除，可由分析进程重新算出
```

只停单元不回退迁移时，表里的旧行会因 `computed_at` 过期被读取方当作 `NO_DATA`；需要立即清空可在停单元后执行 `DELETE FROM farm.pond_water_analysis;`（属主执行）。
