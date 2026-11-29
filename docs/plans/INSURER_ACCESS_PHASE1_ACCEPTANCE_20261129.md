# 保险公司查看授权第 1 期 本机验收记录（2026-11-29）

状态：**合并、联调、演练库迁移验证已完成；本机验收（计划 Task 7 Step 4）待验收子代理执行，结果见第 5 节。未部署。**

对应设计与计划：`docs/plans/INSURER_ACCESS_DESIGN_20261128.md`、`docs/plans/INSURER_ACCESS_PHASE1_PLAN_20261129.md`。
部署说明：`docs/DEPLOYMENT.md` 第 16 节。

---

## 1. 合并

分支 `claude/insurer-access`（基于线上 `514fe78` 的 `3e02246`），`git merge --no-ff` 依次合入：

| 顺序 | 分支 @ 提交 | 内容 |
|---|---|---|
| 1 | `claude/insurer-p1-phone` @ `92cf2a1`（含 Task 1 的 `476c361`） | 070 表与平台管理函数；071 手机号互斥 |
| 2 | `claude/insurer-p1-access` @ `e825a91`（含 Task 3 的 `240d2a9`） | 072 读取函数、073 契约重新批准；农事侧保险查看层与只读替身 |
| 3 | `claude/insurer-p1-api` @ `cb1b659` | 平台后台保险公司接口 |
| 4 | `claude/insurer-p1-web` @ `3a3b270` | 电脑后台“保险公司”页 |

没有冲突（预期会冲突的 `tests/farm/test_insurers_070_postgres.py` 只有 p1-phone 改过，自动合并）。

## 2. 合并后的修正（每项一个提交）

| 项 | 提交 | 内容 |
|---|---|---|
| a | `68c7482` | 070 往返用例在同一事务里按 073 → 072 → 071 先回退已执行的上层迁移，再做 070 的回退 → 执行；原写法在已执行 072 的库上固定失败。 |
| b | `36dfdf3` | `farm.current_insurer()`（072）加 `farm.business_users.status='ACTIVE'`：平台停用的人不再被认作保险人员。072 的回退直接删这个函数，无需改。已核对 `current_insurer` 不在历史投影契约清单里（演练库执行后 `can_read_unit` 的指纹仍是 073 写的 X）。补用例 `test_platform_disabled_person_is_no_longer_insurer`：停用后接口层会话直接 401 `AUTH_REQUIRED`（比“返回空”更严），库里 `current_insurer()` 为空、`insurer_visible_units()` 为 `[]`。测试库 55853 已重新执行 072。 |
| c | `42a94de` | 新增 `tests/admin/test_insurer_admin_postgres.py`（见第 3 节）。`PostgresInsurerStore` 与 070 的签名全部对得上，Python 不用改。接口层长度上限（名称 / 称呼 128、备注 500、基地 500、塘 2000）库里都没有对应上限（只有非空、状态枚举、日期先后），保持接口层上限。070 抛出的 10 个错误码在接口层的映射表里都有。 |
| d | `6c598b8` | 电脑后台“添加人员”：查手机号结果为 `INSURER` 时直接显示“这个手机号不能添加，请联系平台”，不提交添加、不出现“保险”字样。原来未知结果会照常往下提交，再由服务端 `PHONE_NOT_ADDABLE` 拦住。 |
| e | `ebd5a18` | 071 文件头补说明：019:672 的注释（“只改 user_id，守卫触发器不经过”）对 071 的触发器已过时；认领合并也会经过它，但保险人员一方在 `farm.phone_claim_outcome` 里早已判成 CONFLICT，走不到合并。 |

另：全量测试后补 1 个修正 `3399aee`（见 4.1）。

## 3. 真实接口对接（Step 3）

`tests/admin/test_insurer_admin_postgres.py::test_create_member_grant_matrix_revoke_against_070`：接口层（`install_insurer_routes` +
`PostgresInsurerStore`）照常经 HTTP 调用，仓库的 `_protected_rpc` 接到本机测试库 55853 的一个事务，以真实平台超管的会话授权、
以 `huahai_admin_login` 调 `admin_rpc.insurer_*`，报错用线上同一套 `_raise_database_error` 映射；结束回滚。

走过：建保险公司（同一 Key 重放得同一个）→ 加人（11 位进、`+86` 进库、11 位出）→ 改称呼 → 读可选范围 → 新建“指定的塘”授权（生效中）
→ 新建“整个基地”授权（待生效）→ 授权列表 → 矩阵 → 保险公司列表统计 → 收回 → 再收回（按原样返回）→ 旧版本号收回另一条（409 `VERSION_CONFLICT`）→ 改备注。
每一步返回的字段集合都按计划“数据结构”一节逐个核对（`Insurer` 9 个字段、`Member` 6 个、`Grant` 10 个及其 `organization` / `scope` 子结构、
`MatrixGroup`、`GrantOptions`）。种类按九类固定顺序返回并自动补上“基本档案”。通过。

## 4. 全量测试（Step 2，合并并修完 a–e 后跑一次）

- Python：`uv run python -m pytest tests -q`，结果见第 4.1 节。
- admin-web：`npm test` 2738 条中 2728 通过、10 失败；`npm run typecheck` 通过；`VITE_ADMIN_MODE=api npm run build` 通过。
  10 条失败：`ScreenDisabledEntries.test.tsx` 5 条、`CommandScreen.aeration.test.tsx` 3 条在基线 `3e02246` 上同样失败（单独跑这 4 个文件，两边失败清单逐条相同）；
  `DeviceBoardWorkspace.test.tsx`、`App.refresh.test.tsx` 各 1 条只在全量并行跑时超时失败，单独跑通过。都与保险无关，登记为已知，不修。

### 4.1 Python 全量

命令：`uv run python -m pytest tests -q --ignore=` 上述 4 个遥感模块（见第 7 节，缺 numpy / rasterio，收集即报错）。测试库 127.0.0.1:55853。
结果：7066 通过、1037 跳过、98 失败、50 错误（35 分 41 秒）。

把失败 / 错误的 36 个文件在基线 `3e02246` 的代码上、用同一个测试库重跑：基线 136 条失败 / 错误，**合并后多出 12 条**，其余逐条相同。
- 多出的 12 条：Task 5 在 `Tx` 里加的替身判断直接读 `self.insurer_units`，而几个测试替身（`MemoryTx` 一类，借用 `Tx` 的方法、不走 `Tx.__init__`）没有这个属性，
  报 `AttributeError`。提交 `3399aee` 改为 `getattr(self, "insurer_units", None)`（同文件已有 `platform_super_admin` 的写法）后，这 12 条单独重跑全部通过；
  保险相关用例（`test_insurer_access_postgres.py` 等）仍全部通过。
- 基线上就有的 136 条与保险无关，主要是：用例写死了别的会话的测试库端口（55461 / 55811，本机库在 55853，58 + 9 条）、借用 `Tx` 方法的测试替身缺 `screen_stations`、
  SQLite 替身不认 `b.status`、`test_farm_deployment_assets.py` / `test_phase6_deploy_assets.py` 的 4 条（本地无 `admin-web/dist/api`、路由表写法；差异里没有 insurers）等。登记为已知，不修。

## 5. 本机验收（Step 4）

> 由主控另派验收子代理执行，本节留空待填。

## 6. 演练库验证（上线前闸门的本机部分）

演练库：生产备份（线上 `a667005` 时刻，最高迁移 061）恢复到本机 Docker `huahai-insurer-rehearsal-pg`（127.0.0.1:55859，PostgreSQL 16.15），
库 `huahai_iot`；另建快照库 `huahai_iot_pristine`（`CREATE DATABASE … TEMPLATE huahai_iot`，执行任何迁移之前）。
迁移文件用合并并修完 a–e 之后的版本，每步 `-v ON_ERROR_STOP=1`、`lock_timeout=5s`，以 `huahai_owner` 执行。只做了执行 / 回退 / 只读查询，没有导出数据。

三项指标：A = `farm._history_contract_ok()`；B = `farm._history_contract_hash()`；C = 契约里 `farm.can_read_unit(uuid)` 一行的 `expected_fingerprint`（括号内为该函数现算指纹）。

| 步骤 | A | B | C |
|---|---|---|---|
| 执行前 | t | `39d7a31c…f8b1` | `fdbf62fe…2b14`（现算同） |
| 执行 070 后 | t | 同上 | `fdbf62fe…`（同） |
| 执行 071 后 | t | 同上 | `fdbf62fe…`（同） |
| 执行 072 后 | **f**（预期：契约失配） | 同上 | `fdbf62fe…`（现算 `8bc099a9…`） |
| 执行 073 后 | **t** | 同上 | `8bc099a9557a88b46fb7f6e8a30b999c`（现算同） |
| 回退 073 后 | f（预期） | 同上 | `fdbf62fe…`（现算 `8bc099a9…`） |
| 回退 072 后 | t | 同上 | `fdbf62fe…`（现算同） |
| 回退 071 后 | t | 同上 | `fdbf62fe…` |
| 回退 070 后 | t | 同上 | `fdbf62fe…` |
| 重新执行 070–073 后 | t | 同上 | `8bc099a9…` |
| 再执行一遍 070–073（可重复） | t | 同上 | `8bc099a9…`（073 打印 already intact） |

B 全程为 `39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1`。演练库算出的 X 与 073 里写的 X 一致，073 不用改。

**回退彻底**：四个回退执行完后，与快照库逐项比对——`farm` / `admin_rpc` / `iam` / `iot` 四个模式里 938 个函数的定义 + 属主 + 授权、
全部表和视图的授权、全部非内部触发器、列级授权、整张契约表，摘要完全相同。

**执行后的授权核对**（第一次执行与重新执行后各一次）：`huahai_farm_runtime` 能执行 `farm.current_insurer()`（t）、
`huahai_admin_login` 能执行 `admin_rpc.insurer_list()`（t）、`huahai_farm_runtime` 不能读 `farm.insurers`（f）、PUBLIC 不能执行 `admin_rpc.insurer_list()`（f）、
触发器 `guard_insurer_membership` 1 个。

结论：**执行 / 回退 / 重执行三轮，三项指标全部符合。** 演练库保留在“070–073 已执行”状态，快照库 `huahai_iot_pristine` 保留，供最终审查。

## 7. 遗留

- 小程序不在本仓库：养殖公司在小程序里加人 / 改手机号查到 `member_phone_check` 的新结果 `INSURER` 时的显示（应为“这个手机号不能添加，请联系平台”），要在小程序仓库补。
  服务端加人已用 `PHONE_NOT_ADDABLE` 拦住，不会加成。
- `farm.insurer_can_read_unit`（替身事务里的逐塘再核）直接判人员与保险公司在用，没有再判 `business_users.status`；入口 `insurer_access.view` 先经 `current_insurer()`，平台停用的人到不了替身事务。第 2 期接九类数据时留意。
- 测试环境：`tests/test_pond_catalog.py`、`test_remote_monitoring.py`、`test_remote_sensing_refresh.py`、`test_remote_water_quality.py` 需要 numpy / rasterio，项目依赖里没有声明，本机全量跑时排除。
- 已知基线失败：`tests/admin/test_farm_deployment_assets.py` 的几条（role-definitions 写法、day/code/version 参数、本地无 dist），在 `514fe78` 上就失败，与保险无关。
- 各任务审查时记下的 Minor（见 `.superpowers/sdd/…/progress.md`）留给最终审查。
