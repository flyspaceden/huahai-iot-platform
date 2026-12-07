# 保险公司查看授权 第 1 期：底层与平台后台 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development。执行方式按仓库 `CLAUDE.md`“按计划执行多任务开发的固定方式”：写代码 Opus medium、每个任务审查 Opus high、互不冲突的任务同时做、全部完成后最终审查 Opus xhigh。Steps use checkbox (`- [ ]`) syntax.

**Goal:** 平台超级管理员能在电脑后台建保险公司、加保险公司的人、设授权并按塘核对；后端具备“保险公司的人只能读到被授权的塘”的底层通道。做完这一期，保险公司的人还看不到页面（第 2、3 期做）。

**Architecture:** 保险公司是独立的一类单位：五张新表，保险公司的人不写 `farm.company_memberships`。平台管理走 `admin_rpc.insurer_*` 数据库函数 + `/api/iot/admin/v1/insurers…` 接口。读取走新模块 `insurer_access`：先按授权核对“单元 + 数据种类”，再用单元所属养殖公司开只读事务，事务里用“保险查看替身”代替成员关系；SQL 层由 `farm.can_read_unit` 新增的一支兜底。

**Tech Stack:** PostgreSQL（行级策略、SECURITY DEFINER 函数）、Python（FastAPI 风格的现有路由）、React + TypeScript + vitest（admin-web）。

**Spec:** `docs/plans/INSURER_ACCESS_DESIGN_20261128.md`（已定稿）。样稿 `docs/plans/mockups/insurer-access-20261128.html`。执行者两份都要读。

## Global Constraints

- 只在本机做：不部署、不推送、不上传小程序、不连生产。不碰本机 55801 端口的测试库。
- 基线：分支 `claude/insurer-access`（基于线上 514fe78）。各任务从它开分支，做完合回它。
- 迁移放 `sql/baseline/next/`，本期用 070–073，每个带 `rollback/0NN_…_down.sql`，写法照 047：中文文件头（列出每个新对象、属主、授权、依赖、“可重复执行”、回退文件）、`BEGIN;`、`SET LOCAL lock_timeout = '5s'; SET LOCAL statement_timeout = '30s';`、`COMMIT;`。
- 新函数一律 `SECURITY DEFINER`、`SET search_path TO 'pg_catalog'`、全限定名、`REVOKE ALL … FROM PUBLIC`、只授给点名的角色，不授 BYPASSRLS。操作人从会话推出，不从参数拿。
- 新表是平台级的（不属于某家养殖公司）：属主 `huahai_owner`，`REVOKE ALL … FROM PUBLIC` 和 `huahai_farm_runtime`，只给 `huahai_admin_rpc_owner` 需要的列权限（照 047:57-87）。运行时角色读它们一律经函数。
- 保险公司的人**绝不**写入 `farm.company_memberships`。
- 九类数据的代码固定为：`PROFILE` `READINGS` `DEVICES` `ALERTS` `AI` `RECORDS` `PHOTOS` `DOCUMENTS` `WEATHER`；`PROFILE` 必选。
- 四套权限包：`BASIC` = PROFILE, READINGS, DEVICES, WEATHER；`UNDERWRITING` = BASIC + RECORDS, PHOTOS, DOCUMENTS；`RISK` = BASIC + ALERTS, AI；`ALL` = 九类。权限包只是界面上的快捷方式，授权里存实际勾选的种类。
- 授权日期按北京时间：接口收发 `YYYY-MM-DD`；库里 `valid_from` = 开始日 00:00+08，`valid_until` = 结束日次日 00:00+08（不含）。
- 手机号在库里的格式是 `+861xxxxxxxxxx`；凡是按手机号写人的函数都先取 `pg_advisory_xact_lock(hashtextextended('company-super-admin-phone:'||phone,0))`。
- 只支持水产养殖公司（`iot.organizations.business_type='AQUACULTURE'`、`status='ACTIVE'`）。
- “养殖公司的在用人员”统一按现有判断 `farm.person_fully_stopped(uuid)`（019:133-150）来定：这个人有成员关系且该函数为假，就算在用；在所有公司都已停用或已离开的不算。下文写“在用的成员关系”都指这个口径，不另写一套状态判断。
- 每个工作目录用自己的测试库和自己的 `.local/farm-dev/owner-dsn`、`runtime-dsn`（指向本任务的端口）。
- 界面全中文，不出现技术词。
- **不要过度测试**：只写证明主流程和权限安全的少量用例；只跑和改动相关的测试，全量只在 Task 7 跑一次。
- 提交写成 `type(scope): 中文描述`，末尾加 `Co-Authored-By` 行。
- 本机测试库：`HUAI_TEST_PG_NAME=<名> HUAI_TEST_PG_PORT=<口> scripts/dev/live_test_db.sh up` 会卡在 `next/024`（本机契约表是空的）。处理办法照 `docs/plans/AI_WATER_ANALYSIS_PLAN_20261128.md:80`：手工 `psql -v ON_ERROR_STOP=1 -f` 依次执行 025…061，再自己写 `.local/farm-dev/owner-dsn` 和 `runtime-dsn`。

## Review Focus

1. 授权被收回或到期后，下一次请求就拿不到（不依赖退出登录）。→ Task 3 用例 `test_revoked_or_expired_grant_reads_nothing`。
2. 同一口塘被两条授权覆盖、其中一条到期：种类只算还生效的那条。→ Task 3 用例 `test_overlapping_grants_union_only_live`。
3. 授权“整个基地”后新建的塘自动能看；授权“指定的塘”后新建的不能看；塘、基地、公司停用后都看不到。→ Task 3 用例 `test_station_grant_follows_new_units_and_status`。
4. 平台超级管理员带着保险查看替身进来时，不能被当成“公司负责人”拿到全公司。→ Task 5 用例 `test_stand_in_is_never_company_owner`。
5. 养殖公司的微信账号去绑定一个保险公司人员的手机号时，不能把成员关系合并到保险公司的人身上。→ Task 2 用例 `test_farm_person_cannot_claim_insurer_phone`。

---

## 接口（权威，三端共用）

### 数据库函数

Task 1（迁移 070）产出，属主 `huahai_admin_rpc_owner`，只授 `huahai_admin_login`，开头统一 `actor := admin_rpc.role_settings_actor();`（非平台超管抛 `HUAI_REASON:ROLE_FORBIDDEN`）。写函数的 `command_value jsonb` 用法、幂等和审计照 `admin_rpc.set_platform_setting`（047:149-213）。

| 函数 | 返回 |
|---|---|
| `admin_rpc.insurer_list()` | `{items:[Insurer]}` |
| `admin_rpc.insurer_create(p_name text, p_note text, command_value jsonb)` | `Insurer` |
| `admin_rpc.insurer_update(p_insurer_id uuid, p_patch jsonb, p_expected_version bigint, command_value jsonb)` | `Insurer`；`p_patch` 可含 `name` `note` `status` |
| `admin_rpc.insurer_member_list(p_insurer_id uuid)` | `{items:[Member]}` |
| `admin_rpc.insurer_member_add(p_insurer_id uuid, p_display_name text, p_phone text, command_value jsonb)` | `Member` |
| `admin_rpc.insurer_member_update(p_member_id uuid, p_patch jsonb, command_value jsonb)` | `Member`；`p_patch` 可含 `display_name` `status` |
| `admin_rpc.insurer_grant_list(p_insurer_id uuid)` | `{items:[Grant]}` |
| `admin_rpc.insurer_grant_save(p_insurer_id uuid, p_grant_id uuid, p_body jsonb, p_expected_version bigint, command_value jsonb)` | `Grant`；`p_grant_id` 为空 = 新建，否则整条替换 |
| `admin_rpc.insurer_grant_revoke(p_grant_id uuid, p_expected_version bigint, command_value jsonb)` | `Grant` |
| `admin_rpc.insurer_unit_matrix(p_insurer_id uuid)` | `{groups:[MatrixGroup]}` |
| `admin_rpc.insurer_grant_options(p_organization_id uuid)` | `GrantOptions` |

内部辅助（070，属主 `huahai_owner`，不授给任何角色，只被上面的函数和 Task 3 的函数调用）：

- `farm.insurer_grant_unit_rows(p_insurer uuid) RETURNS TABLE(grant_id uuid, unit_id uuid, organization_id uuid, station_id uuid, categories text[], valid_from timestamptz, valid_until timestamptz)`：该保险公司所有未收回的授权展开到单元。“整个基地”展开成基地里当前全部单元。只含在用的单元、在用的基地、在用且是水产养殖类型的公司。不按时间过滤。
- `farm.person_is_active_insurer(p_user uuid) RETURNS boolean`：这个人是否是某家保险公司的在用人员。

Task 3（迁移 072）产出：

| 函数 | 属主 | 授给 | 作用 |
|---|---|---|---|
| `farm.current_insurer() RETURNS jsonb` | `huahai_owner` | `huahai_farm_runtime` | 当前 `farm.actor()` 是在用保险公司的在用人员时返回 `{insurer_id, name, insurer_member_id, alert_push}`，否则 NULL |
| `farm.insurer_visible_units() RETURNS jsonb` | `huahai_owner` | `huahai_farm_runtime` | 当前保险人员此刻能看的单元数组，每项 `{organization_id, organization_name, station_id, station_name, unit_id, name, code, unit_type, categories, valid_until}`；同一单元多条授权时种类取并集、`valid_until` 取最晚；不是保险人员返回 `[]` |
| `farm.insurer_can_read_unit(target uuid) RETURNS boolean` | `huahai_owner` | `huahai_farm_iot_read_owner`、`huahai_farm_runtime`、`huahai_farm_water_read_owner` | 见 Task 3 |

### 数据结构

```
Insurer      {insurer_id, name, status:"ACTIVE"|"SUSPENDED", note, version,
              member_count, grant_count, unit_count, next_expiry:"YYYY-MM-DD"|null}
Member       {insurer_member_id, user_id, display_name, phone:"1xxxxxxxxxx",
              status:"ACTIVE"|"SUSPENDED", wechat_bound:bool}
Grant        {grant_id, organization:{id,name},
              scope:{mode:"STATIONS"|"UNITS",
                     stations:[{station_id,name}],
                     units:[{unit_id,name,unit_type,station_id,station_name}]},
              categories:[code…], valid_from:"YYYY-MM-DD", valid_until:"YYYY-MM-DD",
              state:"PENDING"|"ACTIVE"|"EXPIRED"|"REVOKED", expires_in_days:int|null,
              note, version}
MatrixGroup  {organization:{id,name}, station:{station_id,name},
              units:[{unit_id,name,unit_type,active:[code…],pending:[code…],valid_until:"YYYY-MM-DD"}]}
GrantOptions {organization:{id,name},
              stations:[{station_id,name,units:[{unit_id,name,code,unit_type}]}]}
```

- `Grant.valid_until` 是界面上的结束日（含当天）。`state`：已收回 → `REVOKED`；现在早于开始 → `PENDING`；现在不早于失效时刻 → `EXPIRED`；否则 `ACTIVE`。`expires_in_days` 只在 `ACTIVE` 时有值。
- `unit_count`、`MatrixGroup` 只统计 `PENDING` 和 `ACTIVE` 的授权；`active` 是此刻生效的种类，`pending` 是只在还没开始的授权里出现的种类。
- 新建 / 修改授权的请求体 `p_body`：`{organization_id, scope:{mode, station_ids:[…], unit_ids:[…]}, categories:[…], valid_from, valid_until, note}`。

### 错误码

| 码 | HTTP | 界面文字 |
|---|---|---|
| `ROLE_FORBIDDEN` | 403 | 只有平台超级管理员可以操作 |
| `VALIDATION_FAILED` | 422 | 填写的内容不完整或格式不对 |
| `RESOURCE_NOT_FOUND` | 404 | 没有找到，可能已被删除 |
| `VERSION_CONFLICT` | 409 | 内容已被别人修改，请刷新后再试 |
| `INSURER_NAME_TAKEN` | 409 | 已经有同名的保险公司 |
| `COMPANY_NOT_GRANTABLE` | 422 | 这家公司现在不能授权（已停用，或不是水产养殖公司） |
| `GRANT_SCOPE_INVALID` | 422 | 选的基地或塘不属于这家公司，或已停用 |
| `PHONE_BELONGS_TO_FARM` | 409 | 这个手机号已经是养殖公司的人，不能再加为保险公司的人 |
| `PHONE_BELONGS_TO_OTHER_INSURER` | 409 | 这个手机号已经是另一家保险公司的人 |
| `PHONE_ACTIVE_HERE` | 409 | 这个人已经在这家保险公司里 |
| `PHONE_BELONGS_TO_DISABLED` | 409 | 这个手机号对应的人已被平台停用 |
| `PHONE_BELONGS_TO_INSURER` | 409 | （开通公司 / 加公司超管时，平台看到）这个手机号已经是保险公司的人 |
| `PHONE_NOT_ADDABLE` | 409 | （养殖公司看到）这个手机号不能添加，请联系平台 |

### HTTP 接口

平台后台，前缀 `/api/iot/admin/v1`，全部要求平台超级管理员；写操作要 `Idempotency-Key`（缺 428、超过 256 字符 422）和 CSRF。返回都包在 `{data: …}` 里。

| 方法 路径 | 请求体 | 返回 |
|---|---|---|
| `GET /insurers/catalog` | — | `{categories:[{code,label,hint,required}], presets:[{code,label,use,categories}]}` |
| `GET /insurers` | — | `{items:[Insurer]}` |
| `POST /insurers` | `{name, note?}` | 201 `Insurer` |
| `PATCH /insurers/{insurer_id}` | `{name?, note?, status?, expected_version}` | `Insurer` |
| `GET /insurers/{insurer_id}/members` | — | `{items:[Member]}` |
| `POST /insurers/{insurer_id}/members` | `{display_name, phone}`（11 位） | 201 `Member` |
| `PATCH /insurers/{insurer_id}/members/{member_id}` | `{display_name?, status?}` | `Member` |
| `GET /insurers/{insurer_id}/grants` | — | `{items:[Grant]}` |
| `POST /insurers/{insurer_id}/grants` | 授权请求体 | 201 `Grant` |
| `PATCH /insurers/{insurer_id}/grants/{grant_id}` | 授权请求体 + `expected_version` | `Grant` |
| `POST /insurers/{insurer_id}/grants/{grant_id}/revoke` | `{expected_version}` | `Grant` |
| `GET /insurers/{insurer_id}/unit-matrix` | — | `{groups:[MatrixGroup]}` |
| `GET /insurers/grant-options?organization_id=` | — | `GrantOptions` |

农事侧，前缀 `/api/iot/farm/v1`，身份级会话（不带公司）：

| 方法 路径 | 返回 |
|---|---|
| `GET /me` | 现有字段 + `insurer: {insurer_id, name} \| null` |
| `GET /insurer/me` | `{insurer:{insurer_id,name}, display_name, alert_push}`；不是保险人员 404 |
| `GET /insurer/units` | `{groups:[{organization:{id,name}, station:{station_id,name}, units:[{unit_id,name,code,unit_type,categories,valid_until:"YYYY-MM-DD"}]}]}` |
| `GET /insurer/units/{unit_id}` | `{unit_id,name,code,unit_type,area_value,area_unit,station:{station_id,name},organization:{id,name},categories,valid_until}`；没授权 404 |

第 1 期的农事侧接口只为证明通道走得通；九类数据的接口在第 2 期。

---

### Task 1：数据库——表和平台管理函数（迁移 070）

**在哪做**：工作目录 `huahai-iot-insurer-p1-db`，分支 `claude/insurer-p1-db`；测试库容器 `huahai-insurer-pg16`，端口 55851。

**Files:**
- Create: `sql/baseline/next/070_insurers.sql`
- Create: `sql/baseline/next/rollback/070_insurers_down.sql`
- Test: `tests/farm/test_insurers_070_postgres.py`

**Interfaces:**
- Consumes: `admin_rpc.role_settings_actor()`（016:58）、`admin_rpc.begin_idempotent_write` / `finish_idempotent_write` / `write_success_audit`（用法见 047:149-213、011:191-255）。
- Produces: 上面“数据库函数”里标 070 的全部函数和两个内部辅助；五张表。

表（都在 `farm` 模式）：

| 表 | 关键列和约束 |
|---|---|
| `insurers` | `insurer_id uuid` 主键；`name text` 非空、去首尾空格后唯一；`status` ∈ ACTIVE / SUSPENDED，默认 ACTIVE；`note text`；`version bigint` 默认 1；建改人和时间 |
| `insurer_members` | `insurer_member_id uuid` 主键；`insurer_id` → insurers；`user_id` → `farm.business_users`；`status` ∈ ACTIVE / SUSPENDED；`alert_push boolean` 默认 true；`UNIQUE(insurer_id, user_id)`；部分唯一索引 `(user_id) WHERE status='ACTIVE'`（一个人只能在一家保险公司在用） |
| `insurer_grants` | `grant_id uuid` 主键；`insurer_id`；`organization_id` → `iot.organizations`；`scope_mode` ∈ STATIONS / UNITS；`categories text[]` 非空，CHECK 是九个代码的子集且含 PROFILE；`valid_from`、`valid_until timestamptz`，CHECK `valid_until > valid_from`；`status` ∈ ACTIVE / REVOKED；`note`；`version`；建改人和时间；`revoked_at`、`revoked_by` |
| `insurer_grant_stations` | `(grant_id, station_id)` 主键 |
| `insurer_grant_units` | `(grant_id, unit_id)` 主键；索引 `(unit_id)` |

行为要点：

- `insurer_member_add`：取手机号锁。按手机号找人：没有就新建 `farm.business_users`（姓名、手机号）；有且 `status='DISABLED'` → `PHONE_BELONGS_TO_DISABLED`；有且是养殖公司的在用人员（口径见 Global Constraints）→ `PHONE_BELONGS_TO_FARM`；已是别家保险公司在用人员 → `PHONE_BELONGS_TO_OTHER_INSURER`；已在本保险公司在用 → `PHONE_ACTIVE_HERE`；本保险公司里已停用的 → 恢复为在用并更新姓名。不建电脑后台的影子账号（第 3 期做）。
- `insurer_member_update` 把状态改回 ACTIVE 时，重新做一遍上面的养殖公司和别家保险公司检查。
- `insurer_grant_save`：公司必须在用且是水产养殖类型，否则 `COMPANY_NOT_GRANTABLE`；选的基地 / 单元必须属于这家公司且在用，STATIONS 至少一个基地、UNITS 至少一个单元，否则 `GRANT_SCOPE_INVALID`；种类自动补上 PROFILE 并按固定顺序存；已收回的授权不能再改（`VALIDATION_FAILED`）。修改时整条替换并 `version+1`。
- `insurer_grant_revoke`：置 REVOKED、记时间和操作人。重复收回按幂等返回。
- 每个写函数都写审计（对象类型 `insurer` / `insurer_member` / `insurer_grant`，带前后值）。

- [ ] **Step 1：写失败的测试** `tests/farm/test_insurers_070_postgres.py`，套用 `tests/farm/test_platform_drug_detail_047_postgres.py:31-80` 的做法（整段在一个事务里执行迁移、最后回滚；用 `iam.request_capabilities` + `SET LOCAL ROLE huahai_admin_login` 充当平台超管）。用例：

```python
def test_create_insurer_add_member_and_grant_round_trip():
    # insurer_create → insurer_member_add → insurer_grant_save(UNITS, 两口塘, BASIC 四类)
    # insurer_list 的那一行：member_count == 1, grant_count == 1, unit_count == 2
    # insurer_unit_matrix：两口塘 active == ["PROFILE","READINGS","DEVICES","WEATHER"]

def test_grant_dates_are_beijing_days_and_state_is_derived():
    # valid_from="2026-11-17", valid_until="2027-11-16"
    # 库里 valid_until == 2027-11-17 00:00+08；返回的 valid_until == "2027-11-16"
    # 开始日在将来 → state == "PENDING"，矩阵里种类出现在 pending 不在 active

def test_grant_rejects_other_company_units_and_koi_company():
    # 单元不属于所选公司 → GRANT_SCOPE_INVALID；公司 business_type='KOI' → COMPANY_NOT_GRANTABLE

def test_member_phone_rules():
    # 手机号属于某公司在用成员（person_fully_stopped 为假）→ PHONE_BELONGS_TO_FARM
    # 已在保险公司甲在用，再加到乙 → PHONE_BELONGS_TO_OTHER_INSURER
    # 在所有公司都已停用 / 已离开（person_fully_stopped 为真）的手机号 → 可以添加

def test_non_platform_admin_is_refused():
    # 没有平台超管角色的会话调 insurer_list → ROLE_FORBIDDEN

def test_migration_070_round_trip():
    # 执行 → 回退 → 再执行，不报错；回退后五张表都不存在
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurers_070_postgres.py -q`，预期因函数不存在而失败。
- [ ] **Step 3：写迁移 070 和回退文件**，实现上面的表、函数、授权。
- [ ] **Step 4：跑测试确认通过**，同一条命令，预期 6 passed。
- [ ] **Step 5：提交** `feat(insurer): 保险公司、人员、授权的表和平台管理函数（迁移 070）`。

### Task 2：数据库——手机号互斥（迁移 071）

**在哪做**：工作目录 `huahai-iot-insurer-p1-phone`，分支 `claude/insurer-p1-phone`（从 Task 1 的提交分出）；测试库容器 `huahai-insurer-pg16-b`，端口 55852。

**Files:**
- Create: `sql/baseline/next/071_insurer_phone_exclusive.sql`、`sql/baseline/next/rollback/071_insurer_phone_exclusive_down.sql`
- Modify: `src/huahai_iot_farm/join_requests.py:54-82`（`create()`）
- Test: `tests/farm/test_insurer_phone_071_postgres.py`

**Interfaces:**
- Consumes: `farm.person_is_active_insurer(uuid)`（Task 1）。
- Produces: 养殖公司一侧所有加人路径都拒绝保险公司在用人员的手机号。

要改的函数（都用 `CREATE OR REPLACE`，原文逐字保留只加判断；回退文件恢复原文）：

| 函数 | 位置 | 加什么 |
|---|---|---|
| `farm.member_phone_outcome(p_org uuid, p_phone text)` | 019:159，在 `SELECT … person` 之后（019:169） | 这个人是保险公司在用人员 → 返回 `outcome='INSURER'`、`can_be_new_person=false` |
| `farm.add_member_by_phone(…)` | 021:101，`judged := …` 之后（约 021:133） | `outcome='INSURER'` → `RAISE 'HUAI_REASON:PHONE_NOT_ADDABLE'` |
| `admin_rpc.provision_company_super_admin(…)` | 011:45，人员查找之后（011:77-79） | 是保险公司在用人员 → `RAISE 'HUAI_REASON:PHONE_BELONGS_TO_INSURER'` |
| `farm.phone_claim_outcome(target text)` | 012:80，`SELECT * INTO other` 之后（012:100-102） | `other` 是保险公司在用人员且“我”是养殖公司的在用人员 → `CONFLICT`；“我”是保险公司在用人员且 `other` 是养殖公司的在用人员 → `CONFLICT` |
| 新触发器 `farm.company_memberships` 上 `BEFORE INSERT OR UPDATE OF status` | 新增 | 写入后这个人会成为养殖公司的在用人员（新状态属于 `person_fully_stopped` 认为“还在用”的状态），且该人是保险公司在用人员 → `RAISE 'HUAI_REASON:PHONE_NOT_ADDABLE'` |

- 触发器是兜底，用来盖住批准加入申请（`member_lifecycle.approve` 直接 INSERT）等所有路径。**动手前先在 `sql/postgresql/farm/150_history_projection.sql` 的契约清单里确认 `farm.company_memberships` 的触发器和表权限不在清单内**；如果在，不加触发器，改为在 `member_lifecycle.approve`（`member_lifecycle.py:226-242`）事务里调用 `farm.person_is_active_insurer` 判断，并在提交说明里写明。
- `join_requests.create()`：申请人是保险公司在用人员 → 409 `PHONE_NOT_ADDABLE`，文字“这个手机号不能添加，请联系平台”。`farm.person_is_active_insurer` 没有授给运行时角色，本迁移补一个 `GRANT EXECUTE … TO huahai_farm_runtime`。
- `farm.member_phone_check`、`farm.edit_member_profile` 走 `member_phone_outcome`，自动继承，不用改；在测试里各验一次。

- [ ] **Step 1：写失败的测试**（用 `tests/farm/people_scene.py` 的 `scene` 造公司和人；保险公司和人员用 Task 1 的函数造）：

```python
def test_farm_cannot_add_active_insurer_phone():
    # 公司超管 add_member_by_phone(保险人员手机号) → PHONE_NOT_ADDABLE
    # member_phone_check 同一手机号 → outcome == "INSURER"

def test_open_company_refuses_insurer_phone():
    # admin_rpc.open_company 负责人手机号是保险人员 → PHONE_BELONGS_TO_INSURER

def test_farm_person_cannot_claim_insurer_phone():
    # “我”有在用成员关系，绑定保险人员的手机号 → phone_claim_outcome == "CONFLICT"
    # claim_person_by_phone 抛 PHONE_BELONGS_TO_OTHER；我的成员关系原样不动

def test_blank_wechat_person_claims_precreated_insurer_person():
    # 平台预先加的保险人员；一个没有任何成员关系的新微信身份绑定这个手机号 → 认领成功
    # 之后 farm.person_is_active_insurer(认领后的人) 为真

def test_membership_insert_for_insurer_person_is_blocked():
    # 直接 INSERT farm.company_memberships(ACTIVE) 给保险人员 → PHONE_NOT_ADDABLE

def test_suspended_insurer_member_phone_is_addable_again():
    # 保险人员被停用后，养殖公司 add_member_by_phone 同一手机号成功

def test_migration_071_round_trip():
    # 执行 → 回退 → 再执行
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_phone_071_postgres.py -q`。
- [ ] **Step 3：写迁移 071、回退文件，改 `join_requests.create()`。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_member_management_019_postgres.py tests/admin/test_company_opening_postgres.py -q` 确认原有加人和开通公司没坏。
- [ ] **Step 5：提交** `feat(insurer): 养殖公司与保险公司手机号互斥（迁移 071）`。

### Task 3：数据库——保险读取函数与 `can_read_unit`（迁移 072、073）

**在哪做**：工作目录 `huahai-iot-insurer-p1-read`，分支 `claude/insurer-p1-read`（从 Task 1 的提交分出）；测试库容器 `huahai-insurer-pg16-c`，端口 55853。Task 5 接着在这个目录做。

**Files:**
- Create: `sql/baseline/next/072_insurer_read_access.sql`、`rollback/072_insurer_read_access_down.sql`
- Create: `sql/baseline/next/073_history_contract_reapprove_insurer.sql`、`rollback/073_history_contract_reapprove_insurer_down.sql`
- Test: `tests/farm/test_insurer_read_072_postgres.py`

**Interfaces:**
- Consumes: `farm.insurer_grant_unit_rows`、`farm.person_is_active_insurer`（Task 1）。
- Produces: `farm.current_insurer()`、`farm.insurer_visible_units()`、`farm.insurer_can_read_unit(uuid)`；`farm.can_read_unit` 认保险查看上下文。事务设置项名固定为 `farm.insurer_id`。

迁移 072：

- 三个新函数按“接口”一节的属主和授权建。“此刻生效”的定义：授权 `status='ACTIVE'` 且 `valid_from <= now() < valid_until`，保险公司 `status='ACTIVE'`。
- `farm.insurer_can_read_unit(target)` 为真的条件，全部满足：
  1. `nullif(current_setting('farm.insurer_id', true), '')` 不为空，记为 I；
  2. I 是在用的保险公司，且 `farm.insurer_grant_unit_rows(I)` 里有此刻生效、`unit_id = target` 的行；
  3. 当前身份属于 I：`farm.actor()` 是 I 的在用人员；或者 `current_setting('farm.platform_super_admin', true) = 'true'`（平台预览）。
  
  第 5 期加保险公司的大屏幕账号时只改这个函数的第 3 条，不再改 `can_read_unit`。
- `farm.can_read_unit`：以 023:42-56 的原文为底，逐字保留，只在最外层那组 `OR` 的末尾（大屏幕账号那一支之后）加 `OR farm.insurer_can_read_unit(u.unit_id)`。`CREATE OR REPLACE` 保留属主 `huahai_farm_iot_read_owner` 和现有授权，不新增任何 GRANT / REVOKE（它的授权也算在契约指纹里）。回退文件恢复 023 的原文。

迁移 073（契约重批，照 `024_history_contract_reapprove.sql` 逐步对应）：

- 开头照 026:18-23：契约表不完整（本机是空表）时只 `RAISE NOTICE` 然后正常结束，所以本机执行它是空操作。
- 契约完整时：要求不匹配的条目恰好只有 `farm.can_read_unit(uuid)` 一条；核对它当前指纹等于本任务算出的新值 X；把契约行从 `fdbf62fee8e95e2250e68515e2652b14` 改成 X 并要求影响 1 行；重建 `farm._history_contract_hash()`：024 的全部 CASE 分支原样保留，只把 `can_read_unit` 那一支的条件值换成 X（仍映射到 `4327e9aec5f25fc8b5d7ae79bd2bee23`）；核对属主、授权、配置未变；更新哈希函数自己那一行；最后断言哈希值和执行前相同、`farm._history_contract_ok()` 为真。
- X 的取法：在本机库执行完 072 后 `SELECT farm._history_function_fingerprint('farm.can_read_unit(uuid)'::regprocedure)`（函数名以 `150_history_projection.sql:29` 为准），写成字面量，并在文件头注明取值时间和所在提交。
- 回退文件：恢复 024 的哈希函数文本，契约行改回 `fdbf62fe…`。
- **073 在本机无法真正执行到重批那一段。它的真实验证是上线前在生产备份上的演练，属于部署步骤（见 Task 7 的“上线前闸门”），不在本期本机范围内。** 审查时逐行对照 024。

- [ ] **Step 1：写失败的测试**（`scene` 造两家公司；保险公司和授权用 Task 1 的函数造；以 `huahai_farm_runtime` 身份、设置 `farm.actor_id` / `farm.organization_id` / `farm.insurer_id` 后调用）：

```python
def test_can_read_unit_only_for_granted_units_with_insurer_context():
    # 授权了塘 A（公司甲）。设置 actor=保险人员, organization=公司甲, insurer_id=I
    # can_read_unit(A) 为真；同公司没授权的塘 B 为假
    # 不设置 farm.insurer_id（空串）时 can_read_unit(A) 为假

def test_other_insurers_person_cannot_borrow_context():
    # 保险公司乙的人，把 farm.insurer_id 设成 I → can_read_unit(A) 为假

def test_revoked_or_expired_grant_reads_nothing():
    # 收回后 can_read_unit(A) 为假、insurer_visible_units() == []
    # 另一条授权 valid_until 设到过去 → 同样读不到

def test_overlapping_grants_union_only_live():
    # 塘 A：授权一 BASIC（生效），授权二 ALL（已到期）
    # insurer_visible_units() 里 A 的 categories == BASIC 四类

def test_station_grant_follows_new_units_and_status():
    # 授权整个基地 S：之后新建的塘出现在 insurer_visible_units()
    # 把塘停用 → 消失；把基地置 INACTIVE → 该基地全部消失；公司 SUSPENDED → 该公司全部消失
    # 授权指定塘后新建的塘不出现

def test_visible_units_spans_companies_and_current_insurer_identity():
    # 两家公司各授权一口塘 → insurer_visible_units() 两条，organization_name 各自正确
    # current_insurer() 返回 insurer_id 和 name；保险人员停用后返回 NULL

def test_migrations_072_073_round_trip_locally():
    # 072 执行 → 回退 → 再执行；073 在本机只出 NOTICE、不报错
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_read_072_postgres.py -q`。
- [ ] **Step 3：写 072 和回退文件。**
- [ ] **Step 4：算出 X，写 073 和回退文件。**
- [ ] **Step 5：跑测试确认通过**，再跑 `tests/farm/test_screen_accounts_postgres.py -q` 确认大屏幕账号读塘没坏。
- [ ] **Step 6：提交** `feat(insurer): 保险读取函数与 can_read_unit 保险查看分支（迁移 072、073）`。

### Task 4：后端——平台接口 `/insurers…`

**在哪做**：工作目录 `huahai-iot-insurer-p1-api`，分支 `claude/insurer-p1-api`（从 `claude/insurer-access` 分出，不依赖数据库任务，用假仓库测）。

**Files:**
- Create: `src/huahai_iot_farm/insurer_catalog.py`
- Create: `src/huahai_iot_admin/insurer_admin.py`
- Modify: `src/huahai_iot_admin/api.py:2064-2070` 之后（登记路由）
- Modify: `src/huahai_iot_admin/permission_routes.py:27`（把 `"insurers"` 加进映射到 `surface.backend.access` 的集合）
- Modify: `deploy/nginx-admin-route-map.conf.example:144-149`（放行 `/insurers`）
- Test: `tests/admin/test_insurer_admin_api.py`、`tests/farm/test_insurer_catalog.py`

**Interfaces:**
- Consumes: “数据库函数”一节的 `admin_rpc.insurer_*` 签名。
- Produces:
  - `insurer_catalog.CATEGORIES: tuple[dict, ...]`（九项，顺序即固定顺序，每项 `code` `label` `hint` `required`）、`insurer_catalog.PRESETS: tuple[dict, ...]`（四项，`code` `label` `use` `categories`）、`insurer_catalog.CATEGORY_CODES: frozenset[str]`、`insurer_catalog.normalize_categories(values) -> list[str]`（校验、补 PROFILE、按固定顺序；有未知代码或不是列表时抛 `ValueError`）。标签和说明文字抄设计稿 §5、§6。
  - `insurer_admin.install_insurer_routes(app, *, repository, clock, authenticated_dependency, write_dependency, success, api_error, record_event)`，签名和做法与 `platform_settings.install_platform_settings_routes`（`platform_settings.py:76-157`）一致：`require_platform`、`command_value`、`rpc()` 把仓库错误码按上面的“错误码”表转成 HTTP。
  - `insurer_admin.PostgresInsurerStore(repo)`，每个方法一条 `repo._protected_rpc("surface.backend.access", "SELECT admin_rpc.insurer_…(…)", params, write=…)`。方法名与数据库函数同名（去掉 `admin_rpc.` 前缀）。
- 手机号：接口收 11 位，转成 `+86…` 再传给数据库；返回时去掉 `+86`。规范化沿用开通公司接口（`/organizations/open` 的处理函数）用的那个辅助函数。
- 日期：`valid_from` / `valid_until` 必须是 `YYYY-MM-DD` 且开始不晚于结束，否则 422，不进数据库。

- [ ] **Step 1：写失败的测试**（照 `tests/admin/test_platform_settings_api.py` 的 `build()` / `login()` / `FakeRepo`）：

```python
def test_insurer_routes_are_platform_only():
    # viewer、公司管理员：GET /insurers 与 POST /insurers 都是 403 ROLE_FORBIDDEN，repo.calls == []

def test_create_insurer_passes_name_and_command_value():
    # POST /insurers {name:"保险公司甲"} + Idempotency-Key → 201
    # FakeRepo 收到 insurer_create("保险公司甲", None, command_value)；command_value 含 command_id 和 audit_event

def test_write_requires_idempotency_key():
    # 不带 Idempotency-Key 的 POST /insurers → 428

def test_add_member_normalizes_phone_and_maps_errors():
    # {display_name:"陈经理", phone:"13800135501"} → 仓库收到 "+8613800135501"；返回的 phone == "13800135501"
    # 仓库抛 PHONE_BELONGS_TO_FARM → 409，reason_code 原样

def test_grant_body_is_validated_before_db():
    # categories 含 "FOO" → 422 VALIDATION_FAILED；valid_from > valid_until → 422；repo.calls == []
    # 合法请求：仓库收到的 categories 已补上 PROFILE 且按固定顺序

def test_catalog_lists_nine_categories_and_four_presets():
    # GET /insurers/catalog：categories 9 项且第一项 code=="PROFILE"、required 为真
    # presets 的 code == ["BASIC","UNDERWRITING","RISK","ALL"]，ALL 含九类

def test_route_permission_registered():
    # route_permission("/api/iot/admin/v1/insurers", "GET").code == "surface.backend.access"
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/admin/test_insurer_admin_api.py tests/farm/test_insurer_catalog.py -q`。
- [ ] **Step 3：实现 `insurer_catalog.py`、`insurer_admin.py`，登记路由和权限映射，改 nginx 示例。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/admin/test_farm_deployment_assets.py -q`（它核对 nginx 示例）。
- [ ] **Step 5：提交** `feat(insurer): 平台后台保险公司接口`。

### Task 5：后端——保险查看层与替身

**在哪做**：接 Task 3 的工作目录和分支（`claude/insurer-p1-read`，端口 55853）。

**Files:**
- Create: `src/huahai_iot_farm/insurer_access.py`
- Modify: `src/huahai_iot_farm/repository.py`：`Tx.__init__`（:175-181）、`membership()`（:372-409）、`is_company_permission_owner()`（:411-425）、`permissions()`（:427-447）、`_member_scope_sql()`（:461-478）、`pagination_state`（:285-312）、`run()`（:988-1083）
- Modify: `src/huahai_iot_farm/service.py:203-245`（`FarmService.run` 透传 `insurer_view`，写法照 `screen_account`：有值才传）
- Modify: `src/huahai_iot_farm/api.py`：`/me`（:443）加 `insurer` 字段；`/me/companies`（:527）之后加三个 `/insurer/…` 路由
- Modify: `deploy/farm/nginx-farm-route-map.conf.example:12-15`（放行 `/insurer/`）
- Test: `tests/farm/test_insurer_access_postgres.py`

**Interfaces:**
- Consumes: `farm.current_insurer()`、`farm.insurer_visible_units()`、`farm.can_read_unit` 的保险分支（Task 3）。
- Produces（第 2–4 期都从这里进）：

```python
# src/huahai_iot_farm/insurer_access.py
CATEGORY_PERMISSIONS: dict[str, frozenset[str]] = {
    "PROFILE":   {"structure.unit.read", "structure.station.read"},
    "READINGS":  {"iot.telemetry.read"},
    "DEVICES":   {"iot.telemetry.read"},          # 不给 collection.read：那是全公司设备清单
    "ALERTS":    {"iot.alerts.read"},
    "AI":        {"iot.telemetry.read", "iot.advice.read"},
    "RECORDS":   {"production.read"},
    "PHOTOS":    {"photos.read"},
    "DOCUMENTS": {"reports.read", "lab.read"},
    "WEATHER":   {"iot.weather.read"},
}

@dataclass(frozen=True)
class InsurerView:
    insurer_id: str
    unit_ids: tuple[str, ...]      # 本次事务里允许读的单元
    codes: frozenset[str]          # 本次事务里的只读权限码

def identity(tx) -> dict | None
    # farm.current_insurer() 的结果；不是保险人员返回 None

def visible_units(tx) -> list[dict]
    # farm.insurer_visible_units() 的结果

def view(service, actor, unit_id: str, category: str, operation)
    # 1) 身份级事务里取 identity 和 visible_units；不是保险人员、或该单元不在其中、
    #    或该单元的 categories 不含 category → fail()（404，和单元不存在一样）
    # 2) service.repository.run(actor, 单元所属公司, operation,
    #        insurer_view=InsurerView(insurer_id, (unit_id,), CATEGORY_PERMISSIONS[category] | CATEGORY_PERMISSIONS["PROFILE"]),
    #        read_only=True)
    # 返回 operation(tx) 的结果

def view_by_company(service, actor, category: str, operation) -> list
    # 把开放了 category 的单元按公司分组，每家公司一个只读事务，
    # operation(tx, units) 的结果按公司顺序收集成列表
```

`repository.run` 新增关键字 `insurer_view=None`。有值时：

- 强制 `read_only=True`；`organization_id` 和 `actor` 都必须有，否则直接失败。
- 在写 `farm.admin_id` 的同一处写 `farm.insurer_id`（没有保险查看时写空串，保证不会沿用连接上的旧值）。
- `Tx` 新增 `insurer_units: list[str] | None = None`、`insurer_codes: frozenset[str] = frozenset()`，由 `run` 赋值。

`Tx` 在 `insurer_units is not None` 时的行为：

| 方法 | 行为 |
|---|---|
| `membership()` | 最先判断，返回 `{"membership_id": None, "organization_id": self.org, "user_id": self.actor, "role_code": "INSURER_VIEWER", "status": "ACTIVE", "scope_mode": "SCOPED", "version": 0, "is_reviewer": False}` |
| `is_company_permission_owner()` | 最先判断，返回 `False`（否则平台超管预览会被当成负责人拿到全公司） |
| `permissions()` | 最先判断，直接返回 `set(self.insurer_codes)`，不读职责默认、不读个人调整 |
| `_member_scope_sql(kind, alias)` | `unit`：`{alias}.unit_id=ANY(%s::uuid[])`；`station`：`{alias}.station_id IN (SELECT station_id FROM farm.production_units WHERE unit_id=ANY(%s::uuid[]))`；`group`：`{alias}.group_id IN (SELECT group_id FROM farm.production_units WHERE unit_id=ANY(%s::uuid[]))`；`warehouse`：`FALSE`。参数都是 `self.insurer_units` |
| `pagination_state` | 不查 `farm.member_scopes`；游标绑定值用排序后的 `insurer_units` |

`INSURER_VIEWER` 只是替身里的标记，不加进职责表、`models.RoleCode` 或任何职责列表。`quality_reports.read_scope_sql`（`quality_reports.py:20-46`）的“整个基地共享”规则不能对它生效：在那里对 `INSURER_VIEWER` 直接返回 `FALSE`（第 2 期做报告和检测资料时再按设计稿的规则放开）。

三个路由都用身份级会话（`run(request, None, …)` 进来），不走 `run(request, org, …)`：

- `GET /me`：`row["insurer"]` = `identity(tx)` 里的 `{insurer_id, name}` 或 `None`。
- `GET /insurer/me`：不是保险人员 404。
- `GET /insurer/units`：把 `visible_units` 按公司 › 基地分组，`valid_until` 转成北京时间的结束日。
- `GET /insurer/units/{unit_id}`：`view(service, actor, unit_id, "PROFILE", op)`，`op` 里用 `tx.resource("unit", unit_id)` 取单元（借此证明替身、范围、行级策略在真实读取里都走得通），只返回“HTTP 接口”一节列出的字段。

- [ ] **Step 1：写失败的测试**（`scene.client(name)` 给养殖公司的人；保险人员用 Task 1 的函数造人，再用 `PostgresFarmRepository.session` 给一个身份级会话，做法照 `people_scene.py` 里 `client()` 的实现）：

```python
def test_insurer_person_lists_and_reads_only_granted_units():
    # 授权公司甲的塘 A（BASIC）。GET /insurer/units → 只有 A，categories 四类
    # GET /insurer/units/{A} → 200，name 正确；GET /insurer/units/{同公司的塘 B} → 404

def test_me_reports_insurer_identity():
    # 保险人员 GET /me → insurer.name 正确；养殖公司的人 GET /me → insurer is None
    # 养殖公司的人 GET /insurer/me → 404，GET /insurer/units → groups == []

def test_insurer_person_cannot_use_company_routes():
    # POST /auth/company-context {organization_id: 公司甲} → 403
    # 用身份级会话直接 GET /organizations/{公司甲}/units → 403

def test_stand_in_is_never_company_owner():
    # 直接调 repository.run(actor=保险人员, 公司甲, op, insurer_view=InsurerView(I,(A,),codes),
    #                      platform_super_admin=True, read_only=True)
    # op 里：tx.is_company_permission_owner() 为 False；tx.permissions() == set(codes)
    # tx.resource("unit", A) 成功；tx.resource("unit", B) 404

def test_stand_in_transaction_is_read_only():
    # op 里执行任意 UPDATE → 数据库报只读事务错误

def test_revoke_takes_effect_on_next_request():
    # 收回授权后 GET /insurer/units → groups == []；GET /insurer/units/{A} → 404
```

- [ ] **Step 2：跑测试确认失败** `uv run python -m pytest tests/farm/test_insurer_access_postgres.py -q`。
- [ ] **Step 3：实现 `insurer_access.py`，改 `repository.py`、`service.py`、`api.py`、`quality_reports.py` 和 nginx 示例。**
- [ ] **Step 4：跑测试确认通过**，再跑 `tests/farm/test_screen_accounts_postgres.py tests/farm/test_water_analysis.py tests/farm/test_alert_drills.py tests/admin/test_farm_deployment_assets.py -q`（这些用例的假仓库 `run` 签名很窄，确认透传没有把它们弄坏）。
- [ ] **Step 5：提交** `feat(insurer): 保险查看层与只读替身`。

### Task 6：管理后台——“保险公司”页面

**在哪做**：工作目录 `huahai-iot-insurer-p1-web`，分支 `claude/insurer-p1-web`（从 `claude/insurer-access` 分出，按“接口”一节用假数据做）。

**Files:**
- Create: `admin-web/src/insurers/insurers.api.ts`、`model.ts`、`InsurersPage.tsx`、`InsurerGrants.tsx`、`GrantDrawer.tsx`、`GrantScopePicker.tsx`、`GrantMatrix.tsx`、`InsurerPeople.tsx`、`insurers.css`、`insurers.test.tsx`
- Modify: `admin-web/src/AdminSidebar.tsx:8`（`AdminPage` 加 `'insurers'`）、`:29`（“人员与公司”里 `['organizations','公司']` 之后加 `['insurers','保险公司']`）、`:56`（`platformOnlyPages`）、`:62`（`page === 'insurers'` 也按平台超管判断）
- Modify: `admin-web/src/App.tsx:61`、`:89`、`:111`（懒加载登记）、`:432`、`:588`、`:628`、`:648`（页面清单）、`:522-523` 和 `:631`（渲染分支）
- Modify: `admin-web/src/companyContext.ts:86`（`platformPages`）
- Modify: `admin-web/src/api/http.ts:70`（服务端中文提示放行的路径正则加 `insurers`）
- Modify: `admin-web/src/AdminSidebar.test.tsx:30`（“人员与公司”条目清单）

**Interfaces:**
- Consumes: “HTTP 接口”“数据结构”“错误码”三节。
- Produces: 默认导出 `InsurersPage`（无 props，和 `RoleSettingsPage` 一样）。

各文件的职责：

| 文件 | 职责 |
|---|---|
| `insurers.api.ts` | 类型（`Insurer` `Member` `Grant` `MatrixGroup` `GrantOptions` `Catalog`，字段名与接口一致）、`insurersApi`（每个接口一个函数）、可替换的传输层 `setInsurersTransport` / `adminInsurersTransport` / `demoInsurersTransport`（做法照 `roles/roles.api.ts:131-146`；演示传输用内存数据，同一个 Idempotency-Key 重放同一结果）、`insurerErrorText(reason)`（按“错误码”表出中文） |
| `model.ts` | `presetLabel(categories, catalog): string`、`scopeText(grant): string`、`grantStateLabel(grant): {text, tone}`、`grantSummary(insurerName, draft, options, catalog): string`、`defaultValidUntil(from: string): string` |
| `InsurersPage.tsx` | 保险公司卡片列表 + 新建；选中一家后的页头和两个标签（授权、人员）。大屏幕账号标签第 5 期再加，本期不显示 |
| `InsurerGrants.tsx` | “按授权看 / 按塘看”切换、授权卡片列表、修改 / 延期一年 / 收回（收回要第二次确认） |
| `GrantDrawer.tsx` | 新建 / 修改授权的抽屉：五步表单和底部一句话总结 |
| `GrantScopePicker.tsx` | “整个基地 / 指定的塘和地块”两种选法和树形勾选。不复用 `peopleBoard/ScopePicker`（它绑着人员职责，文案也不对） |
| `GrantMatrix.tsx` | 按塘看的表：行按“公司 › 基地”分组，列是九类，实心点 / 空心圈 |
| `InsurerPeople.tsx` | 人员表、添加、改姓名、停用 / 恢复 |

`model.ts` 的规则（样稿 `docs/plans/mockups/insurer-access-20261128.html` 里 `presetLabel`、`scopeText`、`gStatus` 是参照实现）：

- `presetLabel`：在四套权限包里找和 `categories` 差异（多出的 + 缺少的）最少的一套；差异相同取靠前的。输出“承保核验”或“承保核验，另加：预警”或“全部可看，去掉：养殖记录”，多项用顿号连接，先“另加”后“去掉”。
- `grantStateLabel`：`REVOKED` →“已收回”；`PENDING` →“未开始”；`EXPIRED` →“已到期”；`ACTIVE` 且 `expires_in_days <= 30` →“生效中 · N 天后到期”（警示色）；其余 →“生效中”。
- `defaultValidUntil(from)`：从开始日起一年减一天（`2026-11-29` → `2027-11-28`）。
- `grantSummary`：`保险公司甲 可以看 华海公司 的 示例基地：3 号塘、4 号塘；数据：全部可看；2026-11-17 至 2027-11-16。`“整个基地”时写成“示例基地（整个基地）”。

界面要点：

- 布局、分步、文字以样稿的“① 后台：授权设置”视图为准。组件用 `admin-web/src/design`（`Card` `Tabs` `Segmented` `Drawer` `Switch` `Pill` `Table` `TextField` `Select` `Button` `EmptyState` `ErrorState`）。九类数据用 `Switch` 行（可复用 `roles.css` 的 `.roles-row`）；“基本档案”的开关锁定为开。日期用 `<TextField type="date">`。
- 养殖公司下拉：用现有 `GET /organizations`，只列 `business_type === 'AQUACULTURE'` 且在用的。选定后调 `GET /insurers/grant-options`。
- 修改授权时公司不能改（下拉禁用）。“延期一年” = 用原内容调修改接口，只把 `valid_until` 加一年。
- 出错时就地显示 `role="alert"` 的一行文字（这个仓库的平台页面不用全局提示条）。
- 宽 390 时可用：侧栏以外的内容单列排，矩阵表在自己的容器里横向滚动。
- 实际接口和演示数据两种传输都要能用（`VITE_ADMIN_MODE=demo` 下页面能点）。

- [ ] **Step 1：写失败的测试** `admin-web/src/insurers/insurers.test.tsx`（`vi.mock('../api', …)` 的做法照 `organizations/SuperAdminsDrawer.test.tsx:6-28`）：

```tsx
it('presetLabel 说明加减', () => {
  // UNDERWRITING + ALERTS → "承保核验，另加：预警"
  // ALL 去掉 RECORDS → "全部可看，去掉：养殖记录"；BASIC 四类 → "基础监测"
})
it('defaultValidUntil 是一年减一天', () => { /* "2026-11-29" → "2027-11-28" */ })
it('新建授权提交的字段正确', async () => {
  // 选公司 → 选“指定的塘和地块”勾两口塘 → 点“承保核验”再打开“预警” → 保存
  // mutate 被调用：('/insurers/i1/grants','POST',
  //   {organization_id, scope:{mode:'UNITS',station_ids:[],unit_ids:[u3,u4]},
  //    categories:[…七类 + ALERTS，按固定顺序], valid_from, valid_until, note:''},
  //   {idempotencyKey: expect.any(String)})
})
it('没选任何塘时不能保存', async () => { /* 保存按钮 disabled，总结显示“请先勾选要给看的基地或塘。” */ })
it('收回要第二次确认', async () => { /* 点“收回”不发请求；点“确认收回”才调 …/revoke，带 expected_version */ })
it('添加人员失败时显示对应中文', async () => {
  // mutate 抛 AdminRequestError('PHONE_BELONGS_TO_FARM') → 页面出现“这个手机号已经是养殖公司的人，不能再加为保险公司的人”
})
```

并在 `AdminSidebar.test.tsx` 里补：平台超管的“人员与公司”有“保险公司”，公司管理员没有。

- [ ] **Step 2：跑测试确认失败** `cd admin-web && npx vitest run src/insurers src/AdminSidebar.test.tsx`。
- [ ] **Step 3：实现页面和接线。**
- [ ] **Step 4：跑测试、类型检查和构建** `cd admin-web && npx vitest run src/insurers src/AdminSidebar.test.tsx src/App.permissions.test.tsx src/App.routeChunks.test.tsx && npm run typecheck && npm run build`，预期全部通过（`build` 里包含 CSS 顺序检查）。
- [ ] **Step 5：提交** `feat(admin-web): 保险公司授权管理页面`。

### Task 7：合并、联调、验收与文档

**在哪做**：主工作目录 `huahai-iot-platform-insurer-access-20261128`，分支 `claude/insurer-access`；测试库用 55853 那个（已含 070、072、073），补执行 071。

- [ ] **Step 1：合并** 五条任务分支进 `claude/insurer-access`（顺序：p1-db → p1-phone → p1-read → p1-api → p1-web）。
- [ ] **Step 2：全量测试跑一次** `uv run python -m pytest tests -q` 和 `cd admin-web && npm test && npm run typecheck && npm run build`。
- [ ] **Step 3：真实接口对接一遍**：`tests/admin/test_insurer_admin_postgres.py` 一条用例，用真实数据库走“建保险公司 → 加人 → 新建授权 → 读矩阵 → 收回”，核对每一步返回的字段名和“数据结构”一节一致（Task 4 是用假仓库测的，这一步是它和 Task 1 的对接）。
- [ ] **Step 4：本机验收**（验收子代理 Opus high），电脑后台用真实接口，五条：
  1. 平台超管建保险公司、加人、给两家公司各设一条授权（一条整个基地、一条指定的塘），“按塘看”显示正确。
  2. 用保险人员的身份级会话调 `/insurer/units`：只有授权的塘；同公司没授权的塘 404；收回后立即为空。
  3. 养殖公司添加保险人员的手机号被拒，提示不透露原因；平台给已是养殖公司成员的手机号加保险人员被拒，提示写明原因。
  4. 养殖公司的人员名单、预警接收人选项里没有保险公司的人。
  5. 公司管理员看不到“保险公司”菜单，直接调 `/insurers` 返回 403。
- [ ] **Step 5：写文档**：`docs/plans/INSURER_ACCESS_PHASE1_ACCEPTANCE_20261129.md`（验收记录）；`docs/DEPLOYMENT.md` 新增一节（070–073 的执行顺序和回退、nginx 两处放行、073 的上线前闸门）；设计稿 §16 里本期已定的几项补上结论。
- [ ] **Step 6：提交** `docs(insurer): 第 1 期验收记录与部署说明`。

**上线前闸门（不属于本期本机范围，部署时做，需要用户授权）**：在生产备份恢复出的演练库上依次执行 070–073，核对执行前后 `farm._history_contract_ok()` 都为真、`farm._history_contract_hash()` 的值不变；再执行回退并复核。演练通过之前，072 和 073 不得在生产执行。上线时先核对线上提交号并合并，不能冲掉别的会话的版本。

## 并行安排

| 波次 | 同时做 | 说明 |
|---|---|---|
| 1 | Task 1、Task 4、Task 6 | Task 4 用假仓库、Task 6 用演示数据，都按“接口”一节做 |
| 2 | Task 2、Task 3 | 都从 Task 1 的提交分出；迁移文件不同、测试库端口不同、改的函数不重叠 |
| 3 | Task 5 | 接 Task 3 的目录 |
| 4 | Task 7 | 合并和验收 |

Task 2 和 Task 5 都不改对方的文件（Task 2 改 `join_requests.py` 和 SQL；Task 5 改 `repository.py`、`service.py`、`api.py`、`quality_reports.py`）。两处 nginx 示例分属 Task 4（后台）和 Task 5（农事），是不同的文件。

## 本期不做（后面几期）

- 小程序保险分包、九类数据接口、解除微信绑定（第 2 期）。
- 保险大屏、扫码登录的影子账号、平台预览（第 3 期）。
- 预警提醒（第 4 期）。
- 保险公司的大屏幕账号、后台的“大屏幕账号”标签（第 5 期）。

第 2–5 期各写一份计划，在本期开发期间写，它们依赖的入口就是 Task 5 的 `insurer_access.view` / `view_by_company` 和 Task 3 的数据库函数。
