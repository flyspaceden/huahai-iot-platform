注：本计划的迁移 078–083 已于 2026-12-07 改编号为 094–099（排在已上线的 090–093 之后）

# 地块底座（第 2 期）补充：作物管理

> 本文补充并**覆盖** `INSURER_FIELD_BASE_PHASE2_PLAN_20261205.md`（下称“二期计划”）里所有关于“作物固定五选一、`other` 手填名字”的写法。设计稿 §7.2 同步改。执行方式同二期计划（superpowers:subagent-driven-development）。

## 用户已确认的决定（2026-12-05）

1. 地块作物**不分**“蔬菜 / 水果 / 果树”大类，建地块时直接从作物清单里选。
2. 平台后台加“作物管理”页面，只有平台超级管理员能用。
3. 作物清单**全平台共用一份**（所有养殖公司共用）。
4. **去掉“其他、手填名字”**：建地块只能从清单里选，名字统一。
5. 内置四种（荔枝 `lychee`、龙眼 `longan`、圣女果 `cherry_tomato`、沉香 `agarwood`）：不能删、不能改名，可以停用。报告的低温判断只认这四个编码（按设计稿 §9.1 的国家/行业标准）。
6. 后台新加的作物：只填名字（不能和已有作物重名），没有低温判断；可以改名、停用；**只有没有任何地块用它时才能删**，有地块在用只能停用。
7. 停用：下拉框不再出现；已经选了它的地块不受影响（编辑这块地时，下拉框里仍显示它当前的作物）。
8. 改名：地块页面和以后生成的报告显示新名字；已经生成的报告不变（报告快照生成时就把名字存下来了）。
9. 作物管理页列出：作物名称、有没有低温判断、几个地块在用、在用还是停用。

## 数据约定（覆盖二期计划“数据约定 A/B”的对应部分）

### A'. 数据库（改 081，081 尚未上线，直接改原文件和它的回退、测试）

- 新表 `farm.crops`（全平台共用，不按公司隔离）：
  - `crop_code text PRIMARY KEY`，格式 `^[a-z][a-z0-9_]{1,39}$`；新加作物由数据库生成 `c_` + 12 位小写十六进制。
  - `name text NOT NULL`，去空格后 1–20 字；`btrim(name)` 唯一。
  - `builtin boolean NOT NULL DEFAULT false`；`status text NOT NULL DEFAULT 'ACTIVE'`，只能 `ACTIVE / DISABLED`；`sort_order int NOT NULL DEFAULT 100`。
  - `version bigint NOT NULL DEFAULT 1`、`created_by / created_at / updated_by / updated_at`，写法照 `farm.insurers`（070）。
  - 种子：四种内置（`builtin=true`，`sort_order` 10/20/30/40，顺序荔枝、龙眼、圣女果、沉香）。
  - 触发器：`builtin=true` 的行不能改 `name`、不能删；`crop_code`、`builtin` 建好后不能改。
  - 授权：`huahai_farm_runtime` 只能 SELECT；写只能经下面的 `admin_rpc` 函数。行级安全不需要（全平台共用、只读对所有公司开放）。
- `farm.field_profiles`：**删掉 `crop_name` 列和 `crop_code` 的 CHECK**，改成 `crop_code text NOT NULL REFERENCES farm.crops(crop_code)`（默认 RESTRICT，保证“有地块在用不能删”）。名字一律从 `farm.crops` 取。`field_profile_events` 的 `before_value/after_value` 里照旧记 `crop_code`，另加当时的 `crop_name` 方便查历史。
- 平台管理函数（照 070 的 `admin_rpc.insurer_*`：SECURITY DEFINER、属主 `huahai_admin_rpc_owner`、`search_path=pg_catalog`、全限定名、REVOKE PUBLIC、幂等 `command_id` + 审计 `audit_event` 的写法与 070 一致）：
  - `admin_rpc.crop_list() → jsonb`：`{items:[{crop_code, name, builtin, status, sort_order, version, field_count}]}`，按 `sort_order, name` 排序；`field_count` = 用它的地块档案数（所有公司合计，只给数字）。
  - `admin_rpc.crop_create(name text, command jsonb) → jsonb`：重名报 `HUAI_REASON:CROP_NAME_TAKEN`。
  - `admin_rpc.crop_update(crop_code text, patch jsonb, expected_version bigint, command jsonb) → jsonb`：`patch` 只允许 `name`、`status`、`sort_order`；内置改名报 `HUAI_REASON:CROP_BUILTIN`；版本不对报 `HUAI_REASON:VERSION_CONFLICT`（照 070 的写法）。
  - `admin_rpc.crop_delete(crop_code text, expected_version bigint, command jsonb) → jsonb`：内置报 `CROP_BUILTIN`；有地块在用报 `HUAI_REASON:CROP_IN_USE`。
- 回退：081 的回退一并删 `farm.crops` 和这四个函数（回退原有守卫不变）。
- 083 的 `ai_report_context`：`units` 每项的 `crop_name` 改成从 `farm.crops` 连表取（键名不变）。

### B'. 接口

- 公司侧（`src/huahai_iot_farm`，二期 Task 3）：
  - `GET ORG/crops` → `{items:[{code, name}]}`，只列 `ACTIVE`，按 `sort_order, name`。要 `structure.unit.read`。
  - `GET ORG/units/{unit_id}/field-profile` → `{unit_id, crop_code, crop_name, crop_status, soil_texture, field_capacity_pct, version}`（`crop_name/crop_status` 连表取；没填过时各项 `null`、`version` 为 0）。
  - `PUT ORG/units/{unit_id}/field-profile` 请求体 `{client_command_id, expected_version, crop_code, soil_texture?, field_capacity_pct?}`（**去掉 `crop_name`**）。`crop_code` 不存在报 422 “没有这个作物”；作物已停用、且不是这块地当前的作物时报 422 “这个作物已停用”；其余同二期计划。
  - `FieldProfileSave.crop_code: str`（1–40 字，不再是 `Literal`）。`crop_of(tx, unit_id) → {code, name} | None` 连表取名字。
- 平台侧（`src/huahai_iot_admin`，新建 `crop_admin.py`，照 `insurer_admin.py` 的 `require_platform` / `idempotency_key` / `command_value` 写法，路由前缀并入 `permission_routes.py:27` 那组平台路由）：
  - `GET /crops` → `{items:[{crop_code, name, builtin, status, sort_order, version, field_count, has_cold_rule}]}`；`has_cold_rule` 由程序按低温标准表判断（内置四种里有国标/行标的为 `true`）。
  - `POST /crops` `{name}`；`PATCH /crops/{crop_code}` `{expected_version, name?, status?, sort_order?}`；`POST /crops/{crop_code}/delete` `{expected_version}`（后台部署不允许 DELETE 路由，照保险公司“收回授权”用 POST）。写操作要 `Idempotency-Key`。
  - 错误文案：`CROP_NAME_TAKEN` “已经有同名作物”；`CROP_BUILTIN` “内置作物不能改名或删除，可以停用”；`CROP_IN_USE` “还有地块在用这个作物，只能停用”；`VERSION_CONFLICT` 照现有写法。

### C'. 网页（admin-web）

- 平台区新增“作物管理”页（放在“保险公司”旁边，只有平台超级管理员看得到）：表格列 作物名称 / 低温判断（有 / 无）/ 在用地块数 / 状态；“新增作物”只填名字；行操作：改名（内置不显示）、停用 / 恢复、删除（内置不显示；在用地块数 > 0 时禁用并提示“还有地块在用，只能停用”）。
- 新建地块表单的“作物”下拉改成读 `GET ORG/crops`；去掉“其他”和“作物名称”输入框；编辑已有地块时，若它当前的作物已停用，下拉里仍显示它（标“已停用”）。
- 二期 Task 5 审查留下的四处一起改：读档案失败显示“未读取”而不是“未填写”；只改测点被 `DEPENDENCY_NOT_READY` 拒时提示“基地位置需要先重新核实，才能保存气象站测点”；`pondContextError` 和两个挪设备对话框的次要文字按单元类型写“塘 / 地块”；新建地块后刷新 `bootstrap.units`（不重挂面板）。

## 任务（插进二期执行顺序）

| 任务 | 内容 | 依赖 |
|---|---|---|
| 2.1b | 改 081：`farm.crops`、`field_profiles` 改外键删 `crop_name`、四个 `admin_rpc.crop_*` 函数、回退、测试 | 已合回的 081 |
| 2.3（改） | 二期 Task 3 按 B' 公司侧写；`crop_of` 连表 | 2.1b |
| 2.3b | 平台侧作物管理接口 `crop_admin.py` | 2.1b |
| 2.5b | admin-web：作物管理页 + 地块表单下拉读接口 + 上面四处小修 | 2.3、2.3b 的接口约定 |
| 2.10（改） | 报告取作物名从 `ai_report_context`；低温判断只认四个内置编码 | 原依赖 |

小程序和保险大屏只显示作物名字，不受影响。
