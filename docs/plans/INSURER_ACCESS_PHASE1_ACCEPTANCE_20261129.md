# 保险公司查看授权第 1 期 本机验收记录（2026-11-29）

状态：**合并、联调、演练库迁移验证、本机验收（计划 Task 7 Step 4，五条全部通过，见第 5 节）已完成。未部署。**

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

结论：**五条全部通过；没有发现挡上线的问题，另记 2 条观察（5.7，都不是本期改动带来的，没有修）。** 代码 `claude/insurer-access` @ `0399e9a`，验收中没有改代码。

### 5.1 环境（全部本机回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 测试库 127.0.0.1:55853（`huahai-insurer-pg16-c`，库 `huahai_farm_local_20261015`，已执行 070–073 最新版）。没有碰 55801 / 55859 及其他端口。 |
| 后端 | `.local/insurer-accept/local_api.py`（照第六期 `local_api.py` 的做法）：`create_admin_app` + `FarmService`，后台与农事（小程序）接口同跑在 127.0.0.1:18983；数据库角色与生产相同（`huahai_admin_login` / `huahai_farm_runtime`）；短信写本机 outbox 文件、微信换码用假码（`local-openid-…`）；手机号摘要密钥两侧同一把；`require_login_mfa=False`、`screens_enabled=True`。`PYTHONPATH=src`，本工作目录 `.venv`。 |
| 后台网页 | `VITE_ADMIN_LOCAL_API=http://127.0.0.1:18983 npm run dev:api -- --host 127.0.0.1 --port 14313 --strictPort`（即 `VITE_ADMIN_MODE=api`）。 |
| 浏览器 | Claude 桌面应用内置浏览器，1440×900，走真实登录页：平台超管用“账号密码登录”，公司超管用“短信验证码登录”（验证码取自本机 outbox）。 |
| 保险人员一侧 | 脚本直接调农事 HTTP：假微信登录 → `/me/phone/codes` + `/me/phone` 验证手机号、认领平台加的人 → 拿到身份级会话（不带公司）→ 调 `/insurer/*`。 |
| 造数（都用明显的测试名） | 平台超管 `ins_accept_admin`（直接写 `iam.admin_users` + `PLATFORM_SUPER_ADMIN`）；经真实“开通公司”接口开 **验收甲公司**（公司超管 张甲 13900029001）、**验收乙公司**（公司超管 张乙 13900029002）；各写 1 个基地 2 口塘（甲东基地：甲东1号塘 / 甲东2号塘；乙西基地：乙西1号塘 / 乙西2号塘）；张乙在农事接口加 乙场长 13900029011（场长 / 乙西基地）；组织管理员 `ins_accept_orgadmin`（ORG_ADMIN，范围=乙公司）。保险公司 **验收保险公司甲**、保险人员 **查勘员甲 13900029101** 都在电脑后台界面上建。 |
| 证据 | `.local/insurer-accept/`（`.gitignore` 忽略，只留本机）：`evidence.jsonl`（接口请求与响应要点）、`state.json`（各 ID）、脚本 `setup.py`、`s2_pre.py`、`s2_post.py`、`s345.py`、`s4_put.py`、`api.log`、`vite.log`。 |

测试库里原有约 70 家其他任务测试留下的“保险查看xxxx”保险公司和 140 家养殖公司，验收数据和它们并存，没有清理。

### 5.2 场景 1：平台超管建保险公司、加人、两家公司各一条授权，“按塘看”正确 — **通过**

- 电脑后台（平台超管）“人员与公司 → 保险公司”→ [＋ 新建保险公司]：名称“验收保险公司甲”、备注“第1期本机验收”→ 保存，`POST /insurers` 201；卡片出现“0 人 · 0 条授权 · 0 个塘/地块 · 没有生效中的授权”，详情区显示“在用”。
- “人员”标签：姓名 查勘员甲、手机号 13900029101 → [添加]，`POST /insurers/{id}/members` 201；表格一行“查勘员甲 / 139 0002 9101 / 还没登录过”，提示“已添加查勘员甲。这个人用手机号登录小程序就能看。”，卡片变“1 人”。
- “授权”标签 → [＋ 新建授权]：
  - 授权一：① 验收甲公司 ② **整个基地**，勾“甲东基地”（界面写“2 个塘和地块，以后新建的自动包含”）③ 基础监测 ④ 2026-11-29 至 2027-11-28 ⑤ 备注“验收保单 A-整个基地”→ `POST /grants` 201，返回 `scope.mode=STATIONS`、`stations=[甲东基地]`、`categories=[PROFILE,READINGS,DEVICES,WEATHER]`、`state=ACTIVE`、`expires_in_days=364`。
  - 授权二：① 验收乙公司 ② **指定的塘和地块**，只勾“乙西1号塘” ③ 风险预警 ④ 同上 ⑤ “验收保单 B-指定塘”→ 201，`scope.mode=UNITS`、`categories=[PROFILE,READINGS,DEVICES,ALERTS,AI,WEATHER]`。
  - 保存前底部摘要分别为“验收保险公司甲 可以看 验收甲公司 的 甲东基地（整个基地）；数据：基础监测；2026-11-29 至 2027-11-28。”和“… 验收乙公司 的 乙西基地：乙西1号塘；数据：风险预警；…”。
- 卡片变成“1 人 · 2 条授权 · 3 个塘/地块 · 最近到期 2027-11-28”。
- **“按塘看”**：分两组——“验收乙公司 › 乙西基地”只有 **乙西1号塘**（基本档案、读数和曲线、设备状态、预警、AI 分析和建议、天气 6 个实心点，到期 2027-11-28）；“验收甲公司 › 甲东基地”有 **甲东1号塘、甲东2号塘**（基本档案、读数和曲线、设备状态、天气 4 个实心点，到期 2027-11-28）。**乙西2号塘不出现。** 正确。

### 5.3 场景 2：保险人员的身份级会话 — **通过**

查勘员甲用假微信登录小程序接口、验证手机号 13900029101：`POST /me/phone` 200，`claimed_user_id` 就是平台加的那个人（认领成功）；这个人在 `farm.company_memberships` 里 0 行。之后全程用同一个身份级 token（不重新登录）：

- `GET /me` 200：`insurer = {insurer_id, name:"验收保险公司甲"}`；`GET /insurer/me` 200：`display_name=查勘员甲`、`alert_push=true`。
- `GET /insurer/units` 200：两组——验收乙公司 / 乙西基地 `[乙西1号塘]`（6 类）、验收甲公司 / 甲东基地 `[甲东1号塘, 甲东2号塘]`（4 类），`valid_until=2027-11-28`；**没有乙西2号塘**。
- `GET /insurer/units/{甲东1、甲东2、乙西1}` 200（字段 `unit_id,name,code,unit_type,area_value,area_unit,station,organization,categories,valid_until`）；**`GET /insurer/units/{乙西2号塘}` 404 `RESOURCE_NOT_FOUND`**（同公司没授权的塘）。
- 公司路由不通：`POST /auth/company-context`（乙公司）403 `SCOPE_FORBIDDEN`；`GET /organizations/{乙公司}/units` 403。
- 收回（电脑后台“按授权看”点 [收回] → 行内提示“收回后这家保险公司马上看不到这些塘。”→ [确认收回]，`POST …/revoke` 200，这一条显示“已收回”）：
  - 收回乙公司那条后，马上 `GET /insurer/units` 只剩“验收甲公司 [甲东1号塘, 甲东2号塘]”；乙西1、乙西2 → 404。
  - 再收回甲公司那条后，马上 `GET /insurer/units` → `{"groups": []}`；四口塘全部 404；`/insurer/me` 仍 200（人还在，只是看不到塘）。电脑后台“按塘看”显示“这家保险公司现在看不到任何塘。”

### 5.4 场景 3：手机号互斥的两个方向 — **通过**

- **养殖公司加保险人员的号（不透露原因）**：张乙在电脑后台“人员 → 添加人员”，姓名“想加的人”、手机号 13900029101、养殖员 / 乙西2号塘 → [添加]：抽屉里红字“**这个手机号不能添加，请联系平台**”。网络上只有 `POST …/members/phone-check` 200（返回 `{"outcome":"INSURER"}`，没有姓名、编号），**没有发出** `POST …/members`。
  接口直调 `POST /organizations/{乙}/members` → 409 `PHONE_NOT_ADDABLE`“这个手机号不能添加，请联系平台”；响应原文里没有“保险”二字、没有姓名“查勘员甲”、没有保险公司名；这个人的成员关系仍是 0 行。对照：同一会话加普通新号 乙场长 201。
- **平台加已是养殖公司成员的号（写明原因）**：平台超管在“验收保险公司甲 → 人员”加 13900029002（张乙，乙公司超管）→ 表单下红字“**这个手机号已经是养殖公司的人，不能再加为保险公司的人。**”（`POST /insurers/{id}/members` 409 `PHONE_BELONGS_TO_FARM`）。接口再加 13900029011（乙场长）同样 409 `PHONE_BELONGS_TO_FARM`。

### 5.5 场景 4：养殖公司的人员名单、预警接收人里没有保险公司的人 — **通过**

（在查勘员甲是保险公司在用人员时检查。）

- 张乙电脑后台“人员”页（全部职责 / 全部状态）：只有“张乙（我）/ 公司超级管理员 / 全公司”“乙场长 / 场长 / 乙西基地”两行；`GET /organizations/{乙}/members` 2 条，不含查勘员甲的 user_id。
- “预警 → 提醒设置 → 乙西1号塘（授权给保险公司的那口塘）→ 接收人”：现有接收人 乙场长、张乙；“添加接收人”下拉只有“张乙”“乙场长”。`GET …/units/{乙西1、乙西2}/alert-recipients` 都不含查勘员甲。
- 接口硬塞：`PUT …/units/{乙西1号塘}/alert-recipients`，`user_ids=[查勘员甲]` → 422 `RECIPIENT_NO_ACCESS`“只能选择有这口塘查看权限的在职成员”。

### 5.6 场景 5：公司管理员看不到“保险公司”菜单，直接调接口 403 — **通过**

- 张乙（公司超管，短信登录，后台角色 VIEWER + 乙公司范围）：侧栏“人员与公司”下只有“人员”“公司设置”，整页查找“保险”0 处；地址栏直接打开 `/?workspace=insurers` 被改回首页，仍然没有“保险公司”入口，也没有发出任何 `/insurers` 接口请求。对照：平台超管同一分组下有“公司 / 保险公司 / 人员 / 职责设置”。
- 张乙直调：`GET /api/iot/admin/v1/insurers`、`GET /insurers/catalog`、`GET /insurers/{id}/grants`、`GET /insurers/{id}/unit-matrix`、`POST /insurers` → 全部 **403 `ROLE_FORBIDDEN`“只有平台超级管理员可以操作”**。
- 老式账号密码登录的组织管理员 `ins_accept_orgadmin`（ORG_ADMIN）：`GET /insurers`、`POST /insurers` → 同样 403 `ROLE_FORBIDDEN`。库里没有生成“越权保险”行。

### 5.7 观察（不算失败，没有修）

1. 新建授权抽屉打开后“正在读取养殖公司…”要等约 5 秒：它调的是现有的 `GET /organizations?status=ACTIVE&limit=200`（`admin-web/src/insurers/insurers.api.ts:404`），本机 142 家公司单次约 5.1 秒（现有接口本身慢，不是本期新加的）。另外这里写死 `limit=200`，水产养殖公司超过 200 家后，多出来的公司不会出现在可选项里；线上现在远不到 200，先记下。
2. 保存第一条授权后约 2 秒的一次截图里，授权列表仍显示“还没有授权”、卡片仍是“0 条授权”，而网络上 `POST …/grants` 201 之后紧跟的 `GET …/grants` 已经返回了这条授权；再截一次就正常了。只是刷新时短暂显示旧状态，不影响结果，没有深究原因。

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

- 小程序不在本仓库：养殖公司在小程序里加人时，查手机号接口（`POST …/members/phone-check`）可能返回新结果 `NOT_ADDABLE`，小程序按 `NOT_ADDABLE` 显示“这个手机号不能添加，请联系平台”，要在小程序仓库补（接口对养殖公司一侧不再出现 `INSURER`）。
  服务端加人已用 `PHONE_NOT_ADDABLE` 拦住，不会加成。
- `farm.insurer_can_read_unit`（替身事务里的逐塘再核）直接判人员与保险公司在用，没有再判 `business_users.status`；入口 `insurer_access.view` 先经 `current_insurer()`，平台停用的人到不了替身事务。第 2 期接九类数据时留意。
- 测试环境：`tests/test_pond_catalog.py`、`test_remote_monitoring.py`、`test_remote_sensing_refresh.py`、`test_remote_water_quality.py` 需要 numpy / rasterio，项目依赖里没有声明，本机全量跑时排除。
- 已知基线失败：`tests/admin/test_farm_deployment_assets.py` 的几条（role-definitions 写法、day/code/version 参数、本地无 dist），在 `514fe78` 上就失败，与保险无关。
- 各任务审查时记下的 Minor（见 `.superpowers/sdd/…/progress.md`）留给最终审查。

## 8. 终审修复（2026-11-29，每项一个提交）

终审报告 `.superpowers/sdd/INSURER_ACCESS_PHASE1_PLAN_20261129/final-review-report.md`；主控裁定见同目录 `final-fix-findings.md`。070、071 未上线，直接改原文件，不加新迁移；测试库 55853 按 073 → 072 → 071 回退、再按 070 → 071 → 072 → 073 重新执行。

| 项 | 提交 | 改了什么 |
|---|---|---|
| I-1 | `dfc2676` | 养殖公司查手机号（`POST …/members/phone-check`）遇到保险人员只返回 `{"outcome":"NOT_ADDABLE"}`，不带别的字段、不出现 `INSURER` 和“保险”；库里 `member_phone_outcome` 仍是 `INSURER`（加人判断照旧）。电脑后台人员页按 `NOT_ADDABLE` 提示“这个手机号不能添加，请联系平台”。（§5.4 记录的 `{"outcome":"INSURER"}` 是修复前的结果。） |
| I-2 | `da38d42` | 070 `insurer_grant_save`：修改时原授权里已有的基地 / 塘即使停用也原样保留，只要求新加的在用；新建仍要求全部在用。电脑后台去掉取交集和“不再出现在授权里”等提示；延期一年原样提交原范围；修改抽屉里原授权中停用的基地 / 塘照样显示并勾着，名字后加“（已停用）”，可以取消，总结一句话里同样写出。 |
| I-3 | `28474e9` | 071 新改写 `farm.unbind_member_wechat`（019 原文）与 `farm.edit_member_profile`（027 原文）：目标人是保险公司在用人员（操作人不是平台超管）→ `PERSON_ACTIVE_ELSEWHERE`“这个人还在其他公司，请联系平台处理”（与别的公司在用同一码，不透露保险身份）；071 回退逐字还原两函数。两函数不在历史投影契约清单里。 |
| M-1 | `9823f03` | `docs/DEPLOYMENT.md` §16.3：农事 `/insurer/` 三条要在 edge 与 relay 两层的第一个 map `$huahai_farm_route_allowed` 各加一次。 |

测试结果：
- `uv run python -m pytest tests/farm/test_insurers_070_postgres.py tests/farm/test_insurer_phone_071_postgres.py tests/farm/test_insurer_read_072_postgres.py tests/farm/test_insurer_access_postgres.py tests/farm/test_member_add_postgres.py tests/farm/test_member_management_019_postgres.py tests/farm/test_station_manager_postgres.py -q` → 52 passed。
- `cd admin-web && VITE_ADMIN_MODE=demo npx vitest run src/insurers src/peopleBoard` → 2 files / 29 tests passed；`npm run typecheck` 通过。
