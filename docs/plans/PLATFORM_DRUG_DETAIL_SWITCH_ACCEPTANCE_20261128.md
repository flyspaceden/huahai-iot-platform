# 全平台“详细用药”开关（平台后台可切换）— 验收记录（2026-11-28）

对应计划：`docs/plans/PLATFORM_DRUG_DETAIL_SWITCH_PLAN_20261128.md` 任务 5。
代码：平台 `claude/koi-disease` @ `d13731e`（T1–T4 已合并：047 迁移 `26a0aa7`、农事读取 `8fb5fd7`、后台接口 `73cb263`、后台页面 `a58b106`）。
基线：`d43803b`（临时 `git worktree add --detach`，用完已删）。

**结论：本机联调全部通过（接口探针 34 项 × 2 轮 + 回退演练 5 项 + 启动检查 4 次）；047 相关 Postgres 用例在真实库上全部通过；平台 pytest 与 admin-web vitest 与基线相比没有新增失败。没有发现产品缺陷。**
**没有做：浏览器里点平台开关页、小程序 / 大屏走查、部署、推送。** 详见 §5。

---

## 1. 本机环境（全部本机回环地址）

| 部分 | 做法 |
|---|---|
| 数据库 | 照锦鲤病害验收的做法：`huahai-koi-pg16`（127.0.0.1:55831）只读 `pg_dumpall --roles-only` + `pg_dump -Fc huahai_farm_local_20261015`，恢复到一次性容器 `huahai-drugswitch-t5-pg16`（127.0.0.1:55895，`postgres:16.15-bookworm`）。复制后两边状态相同：047 没执行、`farm._history_contract_ok()` 两边都是 `f`（047 之前就如此，与本次无关，执行 / 回退 047 前后都不变）。原容器没有写入。 |
| 后台账号 | 在临时库里跑 `scripts/farm/local_admin_fixture.py` 的 `prepare_local_admin`（只写临时库）：平台超管 `PLATFORM_SUPER_ADMIN`、公司管理员 `ORG_ADMIN`、查看员 `VIEWER` 等；口令只在私有临时目录，不进仓库。 |
| 后端（两个进程） | ① 农事（小程序）接口 `create_farm_app(..., local_test_mode=True, iot_reader=FarmIotReader(connect))`，127.0.0.1:18995，库角色 `huahai_farm_runtime`；② 后台 + 内嵌农事服务（照 `scripts/farm/run_local.py --admin`：`PostgresAdminRepository` + `FarmService(iot_reader=FarmIotReader)`，`require_login_mfa=False`），127.0.0.1:18996。两个进程都不设 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`。 |
| 登录 | 后台：`POST /auth/login`（带可信 Origin）→ 会话 Cookie + `csrf_token`，写操作带 `X-CSRF-Token` 与 `Idempotency-Key`。农事：`/auth/local-session` → `/auth/company-context`。后台进程内嵌的农事路由用平台超管的后台会话 Cookie 读。 |
| 公司类型 | 水产 `/knowledge` 用同一家演练公司临时切 `AQUACULTURE` 读，读完切回 `KOI`（克隆库原值）；锦鲤接口在 `KOI` 下读。 |
| 启动检查 | 用生产启动路径 `huahai_iot_farm.runtime.build_farm_service()`（`HUAI_FARM_ENABLED=true`、DSN / 口令文件 0600、私有目录 0700），只打印结果码。 |

## 2. 联调结果

### 2.1 迁移与启动检查

| 检查 | 结果 |
|---|---|
| 047 没执行：`build_farm_service()` | ✅ 拒绝启动 `RuntimeError FARM_IOT_READ_CONTRACT_REQUIRED`；逐个核对启动必需函数（25 个），缺的只有 `farm.pathogen_drug_detail_enabled()` |
| 执行 047（`psql -v ON_ERROR_STOP=1 -f`） | ✅ 成功（第一次打印一条“trigger … does not exist, skipping”的 NOTICE，正常）；`pathogen_drug_detail | f | 1`；读取函数属主 `huahai_owner`、SECURITY DEFINER、ACL 只有 `huahai_owner` 与 `huahai_farm_runtime`；运行账号能执行读取函数、不能 SELECT 表；`huahai_admin_login` 能执行 `set_platform_setting` |
| 执行 047 后：`build_farm_service()` | ✅ `STARTUP_OK FarmService`，缺失函数为空 |
| `farm._history_contract_ok()` | ✅ 执行前、执行后、回退后、再执行后都是 `f`（与原库相同，047 不影响） |

### 2.2 接口探针（`probe.py`，第 1 轮 34 / 34；回退再执行 047 后第 2 轮 34 / 34）

“[farm]”= 单独的农事进程 18995，“[admin]”= 后台进程 18996 里内嵌的农事路由。两个进程全程没有重启。

| 检查 | 结果 |
|---|---|
| 平台超管 `GET /platform-settings` | ✅ 200，`pathogen_drug_detail` 关，版本 1，`updated_at` / `updated_by_name` 为 null |
| 切换前 [farm] [admin]：水产 `/knowledge` | ✅ `pathogens.detail_enabled=false`，74 味药 0 味带剂量类字段 |
| 切换前 [farm] [admin]：锦鲤 `/koi/disease-knowledge` | ✅ `detail_enabled=false`，77 味药 0 味带剂量类字段，原始响应里 `withdrawal` 0 次 |
| 公司管理员（ORG_ADMIN）、查看员（VIEWER）`GET` / `PUT` | ✅ 都是 403 `ROLE_FORBIDDEN`；没有写修改记录、没有写审计 |
| `PUT` 缺 `Idempotency-Key` / 缺 CSRF | ✅ 428 `IDEMPOTENCY_KEY_REQUIRED` / 403 `CSRF_REQUIRED` |
| 平台超管 `PUT` 打开（`expected_version=1`，带原因） | ✅ 200，开，版本 2，`updated_by_name` 有值；返回的修改记录第一条 = 从关到开 + 原因 + 操作人；修改记录 +1、审计 +1 |
| 打开后立即 [farm] [admin]：水产 `/knowledge` | ✅ `detail_enabled=true`，74 / 74 味带剂量类字段（水产照原样含 `withdrawal`，74 味） |
| 打开后立即 [farm] [admin]：锦鲤 `/koi/disease-knowledge` | ✅ `detail_enabled=true`，77 / 77 味带剂量类字段，`withdrawal` 仍 0 次 |
| 同一 `Idempotency-Key` 同样内容重放 | ✅ 200，`items` 与 `events` 与第一次完全相同；修改记录、审计都没增加 |
| 同一 `Idempotency-Key` 换了原因 | ✅ 409 `IDEMPOTENCY_KEY_REUSED` |
| 过期版本（`expected_version=1`） | ✅ 409 `VERSION_CONFLICT` |
| 值没变（已开再开） | ✅ 409 `SETTING_UNCHANGED` |
| 原因全空白 | ✅ 422（`REQUEST_INVALID`，请求校验去首尾空格后为空） |
| 以上被拒的请求 | ✅ 都没写修改记录、没写审计 |
| 平台超管 `PUT` 关闭（`expected_version=2`） | ✅ 200，关，版本 3；修改记录新在前：从开到关、从关到开 |
| 关闭后立即 [farm] [admin]：两个接口 | ✅ 都 `detail_enabled=false`、0 味带剂量类字段、0 次 `withdrawal` |
| 关闭后 `GET` | ✅ 与 `PUT` 返回完全相同 |
| 审计 `iot.audit_logs` | ✅ `action=platform.setting.update`、`object_type=platform_setting`、`object_id=pathogen_drug_detail`、操作人 = 平台超管，前后摘要都有 |

### 2.3 回退演练

| 检查 | 结果 |
|---|---|
| 先打开开关（两个接口都带剂量），**在两个进程还在跑时**执行 047 回退（错误顺序演练） | ✅ 回退成功；7 个对象都不在；审计里的 3 条切换记录保留 |
| 回退后 [farm] [admin] 两个接口 | ✅ 照常 200，按**关闭**处理（0 味带剂量），日志警告“详细用药开关读取失败，按关闭处理 (UndefinedFunction)”——没有 500，也没有残留打开状态 |
| 回退后后台 `GET /platform-settings` | ✅ 报错（409 `DATABASE_OPERATION_REJECTED`），不是 200 |
| 停掉服务后 `build_farm_service()` | ✅ 再次拒绝启动 `FARM_IOT_READ_CONTRACT_REQUIRED` |
| 再执行 047 两遍 | ✅ 都成功；`pathogen_drug_detail | f | 1`、`updated_by` 空、修改记录 0 条（默认关）；启动检查通过 |
| 重启两个进程后再跑一遍完整探针（第 2 轮） | ✅ 34 / 34 |

### 2.4 后台页面能否拿到可用的提示（只核对，不改）

`admin-web/src/api/http.ts:70` 只对少数路径（`function-permissions`、`role-definitions` 等）把后端中文 `message` 传给页面，**没有 `platform-settings`**。
所以平台开关页拿到的错误对象里 `message` 是“`VERSION_CONFLICT · trace_id=…`”这样的原因码，后端的中文句子丢了；但 `reasonCode`、`status` 都在。
页面（`PlatformSettingsPage.tsx` 的 `failure()`）只看 `reasonCode` / `status`，用自己的中文：`VERSION_CONFLICT` →“设置已被别人改过，已刷新”、`SETTING_UNCHANGED` →“开关已经是这个状态，已刷新。”，然后重新读取；422 →“请填写修改原因（1–200 字）”；403 →“只有平台超级管理员可以修改平台开关。”。
用临时用例（真实 `http.ts` 请求层 + 上面实测的后端 409 响应体，跑完已删、不提交）核对：两种 409 页面都显示了自己的提示，`reasonCode` 正确。**结论：不影响使用，不用改白名单。**
小问题（T4 审查已记）：冲突 / 未变的提示用的是成功样式（绿色），可在后续顺手改。

## 3. 测试（各跑一次，同一台机器、同样命令）

| 套件 | 命令 | 本分支 `d13731e` | 基线 `d43803b` | 新增失败 |
|---|---|---|---|---|
| 平台 pytest | `uv run --extra dev --extra documents --with numpy --with 'rasterio<1.5' --with scipy --with shapely python -m pytest -q -p no:cacheprovider -rfE`（不设开关、不配测试库） | 6620 passed，70 failed，14 errors，1557 skipped（330 s） | 6605 passed，70 failed，14 errors，1546 skipped（400 s） | **无**：84 个失败 / 出错用例 id 两边逐条相同（`comm` 差集两个方向都为 0）；多出的用例是 T1–T4 新加的，全部通过或在没配测试库时跳过 |
| admin-web vitest | `VITE_ADMIN_MODE=demo npx vitest run` | 2716 passed，8 failed（208 个文件） | 2711 passed，8 failed（207 个文件） | **无**：8 个失败两边相同（`CommandScreen.aeration.test.tsx` 3 个、`ScreenDisabledEntries.test.tsx` 5 个，与 T4 报告一致） |
| admin-web 类型检查 | `npx tsc -b --pretty false` | 通过 | — | — |
| 047 / 开关相关用例（真实临时库 55895，047 已执行、开关为初始状态） | `pytest tests/farm/test_platform_drug_detail_047_postgres.py test_drug_detail_switch.py test_pathogen_guide_api.py test_koi_disease_guide_api.py tests/admin/test_platform_settings_api.py` | **38 passed**（047 迁移用例 11 个全部在真实库上跑，0 跳过） | — | — |

旧失败（只记录，不修）：
- **平台 84 项**与锦鲤病害验收（`KOI_DISEASE_KNOWLEDGE_ACCEPTANCE_20261128.md` §2.1）记录的同一批：没配测试库导致的 `FileNotFoundError: .local/farm-dev/owner-dsn`、`test_koi_fast_series_045_postgres` 14 个 error、`admin-web/dist/api` 没构建导致的 `test_phase6_deploy_assets` / `test_document_candidate` 等。
- **`tests/admin/test_phase6_deploy_assets.py::test_nginx_route_map_exactly_matches_current_admin_openapi` 在基线上就失败**（已有的 role-definitions 三行正则与 openapi 推出的不一致，见 T3 报告），所以新加的两行后台 nginx 白名单没有被这个测试守住；T3 核对过差集里没有 platform-settings 行，本次联调里两条路由都按这两行的方法 / 路径调通。
- 在临时库上顺带跑 `tests/farm/test_koi_business_type_040_postgres.py`：3 个失败，基线 `d43803b` 对同一个库同样 3 个失败——克隆库里演练公司是 `KOI`（锦鲤测试留下的），用例假定它是 `AQUACULTURE`，与本次无关。
- **测试注意（不是产品缺陷）**：`test_platform_drug_detail_047_postgres.py` 假定库里开关是初始状态（关、版本 1）。在已经切换过开关的库上跑，`test_default_off_and_runtime_only_executes_reader` 等 6 个会失败（本次在联调后直接跑出现过）；先回退再执行一遍 047 回到初始状态后 11 个全部通过。

## 4. 证据位置

本机临时目录（会话 scratchpad，未进仓库，不含口令）：`scripts/`（`servers.py`、`probe.py`、`rollback_probe.py`、`startup_check.py`、`fn_check.py`、`prep_admin.py`）、`out/`（`probe-run1.json`、`probe-run2-after-reapply.json`、`startup-*.txt`、`apply047.txt`、`rollback047.txt`、`reapply047.txt`、`pytest-*.log`、`vitest-*.log`、`server-*.log`）。

收尾：两个服务已停；一次性容器 `huahai-drugswitch-t5-pg16` 和卷已删；临时导出的角色 / 库文件、DSN 与口令文件已删；基线工作目录已 `git worktree remove`；主工作目录 `.local/farm-dev` 只在跑数据库用例时临时放过，已删。原容器 `huahai-koi-pg16` 没有写入，仍在运行。

## 5. 没有做的事

- 没有在浏览器里打开电脑后台点“平台开关”页（页面行为由 T4 的 5 个页面用例和 §2.4 的临时用例覆盖，不覆盖版面）。
- 没有在小程序 / 大屏上看剂量显示（它们按接口 `detail_enabled` 显示，本次没改）。
- 没有部署、没有推送。上线步骤见 `docs/DEPLOYMENT.md` §15.2（先 047 再切代码；回退先回代码再回 047；`farm-api.env` 删 `HUAI_PATHOGEN_DRUG_DETAIL_ENABLED`；后台 nginx 两台各加两行）。
- 打开开关前仍须先确认微信小程序服务类目（用户决定，未变）。

## 6. 本次提交

只有本文和 `docs/DEPLOYMENT.md`（第 15、15.1 节开关说明改为平台后台开关；新增 15.2 节）。
