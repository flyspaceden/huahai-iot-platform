# 全平台“详细用药”开关（平台后台可切换）设计与实施计划（2026-11-28）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 把“详细用药”开关从服务器配置文件（`HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`）改成平台后台里一个全平台开关：平台超管可切换、立即生效、不用重启、有修改记录。

**Spec（本节即设计）**
- 用户决定（2026-11-28）：全平台一个开关（不分公司）；现在就做。沿用：默认关；开关打开前要用户确认微信小程序服务类目。
- 开关开时：水产 `GET …/knowledge` 的 `pathogens` 与锦鲤 `GET …/koi/disease-knowledge` 返回剂量类字段（`dose` `course` `not_for` `notes`；水产按原有行为还含 `withdrawal`，锦鲤任何时候都不含）。开关关时都不返回。小程序和大屏已经按接口的 `detail_enabled` 显示，不用改。
- Claude 定的（用户可推翻）：
  - C1 只有有效的平台超管（PLATFORM_SUPER_ADMIN）能看和改；照“职责设置”（迁移 016）的做法。
  - C2 每次切换必须填原因（1–200 字），后台页显示最近 20 条修改记录（时间、操作人、从开到关 / 从关到开、原因）。
  - C3 不做进程内缓存：每次请求多一次主键查询，保证多进程立即一致。
  - C4 缺设置行按关闭处理；读设置出错按关闭处理并记警告（宁可少给剂量）。
  - C5 旧环境变量不再读取，部署说明里写“从 farm-api.env 删掉”。
  - C6 迁移号 047（锦鲤流水号续用；060/061 已被其他会话占用）。

**做法（已比较）**：A 数据库设置表 + 后台页（选定，立即生效、有记录、多进程一致）；B 继续用配置文件、后台只显示（不能切换，不满足要求）；C 存 Redis 等外部存储（平台没有现成依赖，多一套部署）。

**Tech Stack:** PostgreSQL 迁移（`sql/baseline/next/`）；Python/FastAPI（`uv run --extra dev python -m pytest`）；admin-web React 19 + vitest。

**工作目录**：`/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-koi-disease-20261128`，分支 `claude/koi-disease`（@d43803b）。T1–T4 各开独立工作目录并行，做完合并；T5 在主工作目录。

## Global Constraints

- 迁移文件 `sql/baseline/next/047_platform_drug_detail_switch.sql` 与 `sql/baseline/next/rollback/047_platform_drug_detail_switch_down.sql`，头部写法、`BEGIN; SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='30s'; … COMMIT;`、可重复执行，照 040/044/046。
- 不改 `farm.company()`、任何 `iam.*`、045 的 `farm.koi_unit_telemetry`、历史契约清单（`sql/postgresql/farm/150_history_projection.sql:100-170`）里的任何对象。
- 新表不开 RLS、不进 `runtime.py` 的表清单；`huahai_farm_runtime` 对新表没有任何权限，只能执行读取函数。
- 固定名称（各任务按此对接，不得改名）：
  - 表 `farm.platform_settings(setting_key text PRIMARY KEY CHECK (setting_key IN ('pathogen_drug_detail')), enabled boolean NOT NULL DEFAULT false, version bigint NOT NULL DEFAULT 1, updated_at timestamptz, updated_by uuid)`，种子行 `('pathogen_drug_detail', false)` `ON CONFLICT DO NOTHING`。
  - 表 `farm.platform_setting_events(event_id bigserial PRIMARY KEY, setting_key text NOT NULL, enabled_from boolean NOT NULL, enabled_to boolean NOT NULL, version bigint NOT NULL, reason text NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 200), actor uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now())`，只追加。
  - 函数 `farm.pathogen_drug_detail_enabled() RETURNS boolean`（`LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog`，`coalesce((SELECT enabled FROM farm.platform_settings WHERE setting_key='pathogen_drug_detail'), false)`），只授 `huahai_farm_runtime`。
  - 函数 `admin_rpc.get_platform_settings() RETURNS jsonb` → `{"items":[{"key":"pathogen_drug_detail","enabled":bool,"version":int,"updated_at":ts|null,"updated_by_name":str|null}],"events":[{"enabled_from","enabled_to","version","reason","actor_name","created_at"}…最近 20 条，新在前]}`。
  - 函数 `admin_rpc.set_platform_setting(p_key text, p_enabled boolean, p_expected_version bigint, p_reason text, command_value jsonb) RETURNS jsonb`（返回与 get 相同形状）；原因码：非平台超管 → 沿用 016 的拒绝原因；版本不对 `VERSION_CONFLICT`；值没变 `SETTING_UNCHANGED`；原因不合规 `VALIDATION_FAILED`；未知 key `RESOURCE_NOT_FOUND`。幂等、审计（`write_success_audit`，object_type `platform_setting`，before/after `{enabled, version}`）照 016 `update_role_defaults`。两个 admin_rpc 函数授 `huahai_admin_login`。
  - 后台接口 `GET /api/iot/admin/v1/platform-settings`；`PUT /api/iot/admin/v1/platform-settings/pathogen-drug-detail`，请求体 `{"enabled": bool, "expected_version": int, "reason": str}`，要 CSRF 与 `Idempotency-Key`（缺 428），照 `role_settings.py`。
  - 农事侧读取 `huahai_iot_farm.drug_detail_switch.enabled(tx) -> bool`：执行 `SELECT farm.pathogen_drug_detail_enabled() AS enabled`，取 `row.get("enabled") is True`；出错记警告返回 False（串行化冲突 / 死锁照常抛出）。
- 不改小程序、不改大屏（admin-web 只加平台开关页）。
- 提交信息 `type(scope): 描述`，结尾 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`；只 `git add` 自己的路径；不推送不部署。测试只守主要功能。

## Review Focus

1. 047 没执行时：启动检查要明确报缺函数（不是静默当关）——这是上线顺序的依据（T2 测试 + T5 文档）。
2. 两个进程（farm-api 与后台接口进程内嵌的农事服务）切换后都立即生效（T5 实测）。
3. 非平台超管（公司管理员、普通后台成员）看不到页面、调接口 403（T3、T4 测试）。
4. 同一操作编号重放不重复记修改记录（T1 测试）。
5. 回退 047 后再执行一遍，结果一致（T1 测试）。

---

### Task 1: 数据库迁移 047

**Files:** Create `sql/baseline/next/047_platform_drug_detail_switch.sql`、`sql/baseline/next/rollback/047_platform_drug_detail_switch_down.sql`、`tests/farm/test_platform_drug_detail_047_postgres.py`

参照：`sql/baseline/next/016_role_settings.sql`（`role_settings_actor()` 判平台超管、`update_role_defaults` 的幂等 / 锁行 / 版本 / 修改记录 / 审计写法）、`040_org_business_type.sql`（farm 读取函数授权）、`tests/farm/test_koi_business_type_040_postgres.py`（迁移测试写法、`_Savepoint`、`SET SESSION AUTHORIZATION`）。

- [ ] Step 1 写测试（数据库测试；本机测试库见 Task 5 说明）：默认关；`huahai_farm_runtime` 能执行读取函数、`SELECT farm.platform_settings` 被拒；平台超管改开 → 版本 +1、修改记录 1 条、审计 1 条、读取函数返回 true；非平台超管被拒；版本不对 `VERSION_CONFLICT`；值没变 `SETTING_UNCHANGED`；同一 command 重放返回同结果且修改记录仍 1 条；回退后对象都不在，再执行一遍恢复默认关。
- [ ] Step 2 写迁移与回退，回退文件开头照 040 用 `DO` 块做顺序检查。
- [ ] Step 3 跑测试，提交。

### Task 2: 农事侧读取

**Files:** Create `src/huahai_iot_farm/drug_detail_switch.py`、`tests/farm/test_drug_detail_switch.py`；Modify `src/huahai_iot_admin/farm_read.py`（:96）、`src/huahai_iot_farm/api.py`（:1304）、`src/huahai_iot_farm/runtime.py`（启动检查 `functions` 列表加 `farm.pathogen_drug_detail_enabled()`，照 045 那一项）、`tests/farm/test_pathogen_guide_api.py`、`tests/farm/test_koi_disease_guide_api.py`。

- 锦鲤接口：在已有 `run(...)` 事务里调 `drug_detail_switch.enabled(tx)`。
- 水产接口：`FarmIotReader` 加实例属性 `drug_detail_enabled`（可在测试里替换），默认实现照 `farm_read.py` 同函数里已有的 `PostgresFarmRepository(self.connect_factory).run(actor["user_id"], organization_id, drug_detail_switch.enabled, read_only=True)` 写法。
- 去掉两处 `os.getenv("HUAI_PATHOGEN_DRUG_DETAIL_ENABLED")`；全仓库 `src/` 里不再出现这个名字。
- [ ] 测试：`enabled` 对 `{"enabled": True}` / `{"enabled": False}` / `None` / 抛普通 psycopg 错误分别返回 True/False/False/False，串行化冲突照常抛出；两个现有接口测试改为替换读取函数（开、关各一次，断言仍按原样裁剪字段）；启动检查列表含新函数。
- [ ] 跑 `uv run --extra dev python -m pytest tests/farm/test_drug_detail_switch.py tests/farm/test_pathogen_guide_api.py tests/farm/test_koi_disease_guide_api.py -q` 和 runtime 相关测试，提交。

### Task 3: 后台接口

**Files:** Create `src/huahai_iot_admin/platform_settings.py`、`tests/admin/test_platform_settings_api.py`；Modify `src/huahai_iot_admin/api.py`（安装路由，照 :2057-2062 的职责设置）、`src/huahai_iot_admin/permission_routes.py`（:27 加前缀）、`deploy/nginx-admin-route-map.conf.example`（加 `"~^GET:/api/iot/admin/v1/platform-settings$" 1;`、`"~^PUT:/api/iot/admin/v1/platform-settings/pathogen-drug-detail$" 1;`）。

参照 `src/huahai_iot_admin/role_settings.py`（`require_platform`、`Idempotency-Key` → uuid5 command_id、`_protected_rpc("surface.backend.access", …, write=True)`）。

- [ ] 测试：非平台超管 403；PUT 缺 `Idempotency-Key` 428；原因空或超 200 字 422；正常 GET/PUT 把参数原样传到 `admin_rpc.get_platform_settings` / `set_platform_setting`；`tests/admin/test_phase6_deploy_assets.py` 不新增失败（基线已有失败照记）。
- [ ] 跑测试，提交。

### Task 4: 后台网页“平台开关”页

**Files:** Create `admin-web/src/platform/PlatformSettingsPage.tsx`、`admin-web/src/platform/platformSettings.api.ts`、`admin-web/src/platform/PlatformSettingsPage.test.tsx`；Modify `admin-web/src/AdminSidebar.tsx`、`admin-web/src/companyContext.ts`、`admin-web/src/App.tsx`、`admin-web/src/access-local.tsx`——凡是 `'roles'`（职责设置页）出现的地方照着加 `'platform-settings'`。参照 `admin-web/src/roles/RoleSettingsPage.tsx`、`roles/roles.api.ts:136-142`（演示 / 接口两种 transport，写操作 `adminApi.mutate` 带 idempotencyKey）。

页面：侧栏“系统”组下“平台开关”，只有平台超管可见。一行“详细用药（用法用量、疗程、不能用于、注意事项）”+ 当前状态 + 切换按钮；切换弹出确认框，必须填原因（1–200 字），打开时确认框额外提示“打开前请确认微信小程序服务类目已包含相关类目；所有用药内容仍为参考建议”；版本冲突时提示“设置已被别人改过，已刷新”并重新读取；下方最近修改记录表。用 `App.useApp()` 拿 message / modal，不用静态方法（如该项目有同类约定，照现有页面）。

- [ ] 测试：平台超管看到页面和当前状态；非平台超管侧栏无入口；切换时不填原因不能提交；提交调用带 `expected_version` 和原因；冲突后重新读取。
- [ ] `npx vitest run src/platform` 与 `npx tsc -b`（或项目现有类型检查命令）通过，提交。

### Task 5: 文档与联调

**Files:** Modify `docs/DEPLOYMENT.md`（病原 / 锦鲤用药开关两处改为“平台后台 → 平台开关”，默认关、立即生效、不用重启；新增一小节：先执行 047 再切代码——启动检查缺函数会拒绝启动；回退先回代码再回 047；`HUAI_PATHOGEN_DRUG_DETAIL_ENABLED` 不再读取，从 farm-api.env 删掉；后台 nginx 两行白名单）；Create `docs/plans/PLATFORM_DRUG_DETAIL_SWITCH_ACCEPTANCE_20261128.md`。

- [ ] 本机测试库（复制 `huahai-koi-pg16` 的做法见 `KOI_DISEASE_KNOWLEDGE_ACCEPTANCE_20261128.md`）执行 047 → 起后端 → 用平台超管经后台接口切开 → 水产 `/knowledge` 与锦鲤 `/koi/disease-knowledge` 立即带剂量（锦鲤仍无 `withdrawal`）→ 切关 → 立即不带；非平台超管 403；没执行 047 时启动检查报缺函数；回退 047 后再执行一遍。
- [ ] 全量测试对比 d43803b 基线，无新增失败；写验收记录，提交。
