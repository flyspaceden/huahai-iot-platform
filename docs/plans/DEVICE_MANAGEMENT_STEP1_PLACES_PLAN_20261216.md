# 基地与设备重做 第 1 步：打通地方 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**状态：** 用户 2026-12-16 已同意开发；本机开发和验收完成，未合并、未上线。

**Goal:** 公司只在顶栏选一次；在一个基地页里建基地、建塘、建地块、停用、恢复，中途不出现管理组和启用，也不跳到别的页面。

**Architecture:** 后端加两个只读接口（基地列表、基地详情），改三个现有写接口（建基地、建单元、改单元），一次只改函数的小迁移。网页新增 `places/` 目录放基地列表和基地页；公司选择集中到 `companySelection.ts`，由 `CompanyScope` 在换公司时让页面重新挂载，各页面自己的公司下拉框去掉。

**Tech Stack:** FastAPI、psycopg、PostgreSQL 16；React 19、Vite、TypeScript、vitest；现有设计组件 `admin-web/src/design/`。

**Spec:** `docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md` 第 5、6、8.1、8.2、10（第 1 步）、11、16 节；样稿 `docs/plans/mockups/device-management-20261216.html`。

## Global Constraints

- 档位 **L2**：合并 main、执行迁移、改 nginx、发布，逐次要用户同意。分支从最新 `origin/main` 建。
- 不要过度测试：只写本计划列出的测试，不补文案、样式和罕见分支的测试。
- 测试库：`HUAI_TEST_PG_NAME=huahai-devredesign-pg16 HUAI_TEST_PG_PORT=55871 scripts/dev/live_test_db.sh up`。脚本停在 `next/024` 是已知问题，跳过它，按顺序手工执行 `025` 起的迁移，再写四个连接文件。
- 网页上不出现“管理组”“测点”“生产单元”“经营主体”。不加解释性的小字（“Let the layout do the explaining”）。
- 权限由后端判断，网页只决定显不显示按钮。新接口同时检查功能权限、公司、基地或塘的范围。看不到的基地一律 404。
- 旧的调用方式和旧命令重放不变：新加的选填字段没带时，不进命令摘要。
- 自动建的组叫“默认分组”。修改塘和地块时，系统写的原因是“在基地页修改”。基地类型存 `MIXED`。
- 选公司的顺序：地址栏 → 上次用的 → 第一家。
- 仓库是公开的：不写秘密，不写真人姓名、手机号、公司真名。
- 提交信息用 `type(scope): 描述`，末行 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`。

## 开工前已经查实的

- **公司负责人现在建不了基地。** 2026-12-16 在本地测试库用开通流程建的负责人账号实际试过：三个 `admin_rpc.create_station` 都报 `ROLE_FORBIDDEN`。它们只认旧角色和个人授权，不认公司负责人。把条件加上 `iam.company_full_access_active(...)` 后，负责人能建、能启用，给别家公司建仍被拒绝，不需要新的授权。所以第 1 步要一次迁移（设计稿原写“不改数据库结构”：表和数据确实不动，只改这三个函数）。
- **区域图读不出来时没有“地区中心”可用：** 中心点就在区域图那份数据里。改成依次试区、市、省；都读不到就先不存位置，照样能建，基地页显示“还没有地图位置”和“去选”。
- **第 1 步停用基地的限制还是现在的规则：** 名下有没报废的盒子就不能停用，拆回的也算。设计稿本来就放在第 4 步改。

## Review Focus

1. 旧链接和收藏只有 `station_id`、没有 `company_id` → 顶栏选到这个基地所属的公司，不是上次用的那家（Task 6）。
2. 建基地时网断了，再点一次 → 只有一个基地，并且在用（Task 2）。
3. 升级前发出、升级后才重放的建塘命令 → 返回原来的结果，不报“内容不同”（Task 3）。
4. 只分到一个塘组的人打开基地 → 只看到自己的塘，看不到别的塘和盒子，也没有改不了的按钮（Task 5、9）。
5. 区域图服务打不开 → 基地照样建得成（Task 8）。

## 任务顺序

| 批次 | 可以同时做 |
|---|---|
| 1 | Task 1、2、3、4、6 |
| 2 | Task 5（用到 4）、Task 7（用到 6） |
| 3 | Task 8（用到 5、6） |
| 4 | Task 9（用到 3、8） |
| 5 | Task 10 |

---

### Task 1: 公司负责人能建基地（迁移 133）

**Files:**
- Create: `sql/baseline/next/133_company_owner_create_station.sql`、`sql/baseline/next/rollback/133_company_owner_create_station_down.sql`
- Test: `tests/admin/test_station_create_owner_postgres.py`

**Interfaces:**
- Produces: 三个 `admin_rpc.create_station`（11、12、13 个参数）签名和返回不变。编号开工时若被占，取下一个空号（120–129 留给摄像头）。

- [ ] **Step 1: 写失败的测试。** 复用 `test_company_opening_postgres` 的 `tx`、`platform_admin`、`open_company`、`new_phone`、`call_as`；在事务里补 `station:update` 的 `iam.permissions`、`iam.role_permissions`（平台超管）和 `iam.function_permission_catalog` 三行，因为测试库没有种子。

```python
@pytest.mark.parametrize("variant", ["plain", "address", "monitoring"])  # 11 / 12 / 13 个参数
def test_company_owner_creates_and_activates_base(variant):
    with station_tx() as (c, platform):
        org, owner = opened(c, platform)
        made = create(c, owner, org, org, variant)
        assert made["status"] == "INACTIVE" and made["organization_id"] == str(org)
        assert activate(c, owner, org, made)["status"] == "ACTIVE"

@pytest.mark.parametrize("variant", ["plain", "address", "monitoring"])
def test_company_owner_cannot_create_base_for_other_company(variant):
    with station_tx() as (c, platform):
        org, owner = opened(c, platform)
        other, _ = opened(c, platform)
        with pytest.raises(psycopg.Error, match="ROLE_FORBIDDEN"):
            create(c, owner, org, other, variant)  # 拿的是自己公司的授权，建到别家

@pytest.mark.parametrize("variant", ["plain", "address", "monitoring"])
def test_owner_with_leftover_personal_settings_still_creates(variant):
    with station_tx() as (c, platform):
        org, owner = opened(c, platform)
        leave_personal_setting(c, org, owner)  # 停用成员时留下的：不继承职责权限、没有任何授权
        assert create(c, owner, org, org, variant)["status"] == "INACTIVE"
```

- [ ] **Step 2: 运行，确认失败。** `uv run pytest tests/admin/test_station_create_owner_postgres.py -q` → 第一个测试三个参数都 FAIL，`ROLE_FORBIDDEN`。
- [ ] **Step 3: 写迁移。** 三个函数从当前库 `pg_get_functiondef` 原文复制，只把开头的权限判断换成下面这段；属主和授权不变；`BEGIN`/`COMMIT`，`lock_timeout` 5 秒，可重复执行。回退脚本原样恢复三个旧函数。

```sql
IF (iam.function_override(actor,organization_id_value,'station:update') IS FALSE
    AND NOT iam.company_full_access_active(actor,organization_id_value)) OR NOT (
  iam.function_override(actor,organization_id_value,'station:update') IS TRUE
  OR iam.company_full_access_active(actor,organization_id_value)
  OR EXISTS (SELECT 1 FROM iam.user_roles AS binding JOIN iam.roles AS role ON role.role_id = binding.role_id
    WHERE binding.user_id = actor AND role.role_code IN ('PLATFORM_SUPER_ADMIN', 'ORG_ADMIN')
      AND binding.valid_from <= now() AND (binding.valid_until IS NULL OR binding.valid_until > now()))
) THEN RAISE EXCEPTION 'HUAI_REASON:ROLE_FORBIDDEN'; END IF;
```

- [ ] **Step 4: 执行 → 回退 → 再执行，然后运行测试。** 同上命令，再加 `tests/admin/test_station_address.py tests/admin/test_station_remote_postgres.py` → PASS。
- [ ] **Step 5: 提交** `fix(admin): 公司负责人能新建基地（迁移 133）`

### Task 2: 建好基地接着启用

**Files:**
- Modify: `src/huahai_iot_admin/phase2.py:715-772`（`create_station`）、`admin-web/src/GatewayStationCreate.tsx`（去掉“创建和启用是两个步骤”）
- Test: `tests/admin/test_phase2_metadata_crud.py`（改 227、427 两处旧断言，加两个测试）

**Interfaces:**
- Produces: `POST /api/iot/admin/v1/stations` 返回 201，`data.status` 正常是 `ACTIVE`、`data.version` 是启用后的版本；启用失败仍返回 201，`data.status` 是 `INACTIVE`。网页据此显示“还没启用”。

- [ ] **Step 1: 写失败的测试**

```python
def test_created_base_is_active_and_retry_keeps_one():
    first = post_station(client, "same-key", body)
    again = post_station(client, "same-key", body)
    assert first.status_code == again.status_code == 201
    assert first.json()["data"]["status"] == again.json()["data"]["status"] == "ACTIVE"
    assert first.json()["data"]["station_id"] == again.json()["data"]["station_id"]
    assert len([s for s in listed(client) if s["name"] == body["name"]]) == 1

def test_created_base_is_returned_when_activation_fails(monkeypatch):
    monkeypatch.setattr(repo, "transition_station", raises("STATION_ACTIVE_ORGANIZATION_REQUIRED", 409))
    made = post_station(client, "k", body)
    assert made.status_code == 201 and made.json()["data"]["status"] == "INACTIVE"
```

- [ ] **Step 2: 运行，确认失败。** `uv run pytest tests/admin/test_phase2_metadata_crud.py -q` → 新测试 FAIL，状态是 `INACTIVE`。
- [ ] **Step 3: 实现。** 建好后，若返回状态是 `INACTIVE`，用同一个 `Idempotency-Key`、`route_key="station.transition"`、`expected_version=item.version` 调 `repo.transition_station`。只接住 `run_write` 抛出的业务错误，返回刚建的基地；网络和数据库异常照常往外抛，客户端用同一个键重试即可。
- [ ] **Step 4: 运行测试** → PASS。
- [ ] **Step 5: 提交** `feat(admin): 新建基地后直接启用`

### Task 3: 建塘、建地块不用先有组，地块一次存完

**Files:**
- Modify: `src/huahai_iot_farm/models.py:303-309`、`service.py:409-474`、`repository.py:575-600`、`field_profiles.py:94-140`
- Test: `tests/farm/test_unit_create_postgres.py`（新，用 `people_scene`）

**Interfaces:**
- Produces: `UnitCreate` 新增选填 `group_id`（原来必填）、`station_id: UUID`、`crop_code: str`、`soil_texture: "SAND"|"LOAM"|"CLAY"`、`field_capacity_pct`。
- Produces: `field_profiles.apply_profile(tx, unit_id, *, expected_version, crop_code, soil_texture, field_capacity_pct) -> dict`，原 `save` 改用它。
- Produces: 返回在原单元字段上多一个 `field_profile`（没带作物时没有这个键）。多个组没选时报 `GROUP_REQUIRED`，422，“这个基地有几个分组，请选一个”。

- [ ] **Step 1: 写失败的测试**

```python
def test_first_pond_makes_one_default_group_even_when_two_people_create(scene):
    base = empty_base(scene)
    made = in_parallel(lambda n: post_unit(scene.owner, station_id=base, code=n), ["1", "2"])
    assert [r.status_code for r in made] == [201, 201]
    assert group_names(base) == ["默认分组"]

def test_unit_create_group_rules(scene):
    one, two = base_with_groups(scene, 1), base_with_groups(scene, 2)
    assert post_unit(scene.owner, station_id=one, code="1").json()["group_id"] == groups(one)[0]
    assert error(post_unit(scene.owner, station_id=two, code="1"), 422) == "GROUP_REQUIRED"
    assert post_unit(scene.owner, group_id=groups(two)[1], code="1").status_code == 201

def test_field_with_crop_is_saved_together_or_not_at_all(scene):
    ok = post_unit(scene.owner, station_id=base, unit_type="FIELD", name="一号地", crop_code=crop, soil_texture="LOAM")
    assert ok.json()["field_profile"]["crop_code"] == crop
    assert post_unit(scene.owner, station_id=base, unit_type="FIELD", name="二号地", crop_code="没有").status_code == 422
    assert unit_names(base) == ["一号地"]

def test_permission_and_scope(scene):
    # 有“建和改塘”、没有“建和改管理组”的人也能在空基地建塘
    assert post_unit(scene.unit_editor, station_id=empty_base(scene), code="1").status_code == 201
    assert post_unit(scene.worker, station_id=base, code="9").status_code == 403
    assert post_unit(scene.owner, station_id=other_company_base, code="9").status_code == 404

def test_command_sent_before_upgrade_still_replays(scene):
    # 直接写一条按旧字段（group_id,name,unit_type,code,area_value,area_unit）算摘要的回执，再用同一命令编号调用
    assert replay.json()["replayed"] is True and replay.json()["unit_id"] == old_unit
```

- [ ] **Step 2: 运行，确认失败。** `uv run pytest tests/farm/test_unit_create_postgres.py -q` → FAIL（缺 `group_id` 422）。
- [ ] **Step 3: 实现。** 模型校验：`group_id` 和 `station_id` 至少一个，两个都给时组必须属于该基地；作物和土壤字段只许 `FIELD`，有土壤资料就必须有作物。没给组时先 `tx.resource("station", …)`，再取锁 `pg_advisory_xact_lock(hashtextextended('farm-default-group:'||station_id,0))`，然后只数在用的组。建组、建单元、存作物都放在同一个命令的 `apply()` 里。`create:units` 的摘要去掉没带的 `station_id`、`crop_code`、`soil_texture`、`field_capacity_pct`。新字段不能落进 `production_units` 的插入列。
- [ ] **Step 4: 运行测试**，再加 `tests/farm/test_field_profiles_postgres.py tests/farm/test_unit_profiles.py` → PASS。
- [ ] **Step 5: 提交** `feat(farm): 建塘和地块时自动归组，作物一起保存`

### Task 4: 还装着盒子的塘和地块不能停用

**Files:**
- Create: `src/huahai_iot_farm/place_boxes.py`
- Modify: `src/huahai_iot_farm/unit_profiles.py:123-130`
- Test: `tests/farm/test_place_boxes_postgres.py`（用 `test_collection_postgres.collection_scene`）

**Interfaces:**
- Produces: `place_boxes.cancelled(tx, gateway_ids) -> set[str]`：最近一次接入是 `CANCELLED`，并且平台从没收到过它的联系和读数。
- Produces: `place_boxes.in_unit(tx, unit_id) -> list[dict]`：`[{"gateway_id", "name"}]`，现在装在这里的盒子，不含上面那种。
- Produces: 停用被拒时报 `UNIT_BOX_INSTALLED`，409，“这里还装着盒子，请先拆回或换到别的地方”。

- [ ] **Step 1: 写失败的测试**

```python
def test_unit_with_box_cannot_be_deactivated_until_box_leaves(collection_scene):
    c = collection_scene
    c.deploy(c.gateways[0], c.s.ids["ua"])
    with pytest.raises(FarmError) as refused:
        deactivate(c, c.s.ids["ua"])
    assert refused.value.code == "UNIT_BOX_INSTALLED" and status(c, "ua") == "ACTIVE"
    c.deploy(c.gateways[0], c.s.ids["ub"])
    assert deactivate(c, c.s.ids["ua"])["status"] == "INACTIVE"

def test_cancelled_box_that_never_reported_does_not_block(collection_scene):
    planned_box(c, c.s.ids["ua"], phase="CANCELLED", contact=None)
    assert deactivate(c, c.s.ids["ua"])["status"] == "INACTIVE"

@pytest.mark.parametrize(("phase", "contact"), [("CANCELLED", "now"), ("WAITING_DEVICE", None)])
def test_other_planned_boxes_still_block(collection_scene, phase, contact):
    planned_box(c, c.s.ids["ua"], phase=phase, contact=contact)
    with pytest.raises(FarmError): deactivate(c, c.s.ids["ua"])
```

- [ ] **Step 2: 运行，确认失败。** `uv run pytest tests/farm/test_place_boxes_postgres.py -q` → FAIL（没有 `place_boxes`）。
- [ ] **Step 3: 实现。** 盒子清单用 `farm.collection_gateway_catalog()`，现在装在哪用 `collection_repository.current(tx, "GATEWAY", id)`（也认只登记了目标塘、还没有部署记录的盒子），接入阶段和联系时间用 `farm.device_gateway_link`，读数用 `farm.device_last_data`。`patch()` 在 `tx.resource("unit", unit_id, True)` 锁住这一行之后、`status` 从 `ACTIVE` 改成 `INACTIVE` 时检查；恢复和改别的字段不查。
- [ ] **Step 4: 运行测试**，再加 `tests/farm/test_unit_profiles_postgres.py` → PASS。
- [ ] **Step 5: 提交** `feat(farm): 装着盒子的塘和地块不能停用`

### Task 5: 基地列表和基地详情接口

**Files:**
- Create: `src/huahai_iot_farm/bases.py`
- Modify: `src/huahai_iot_farm/api.py:1686` 附近、`deploy/farm/nginx-farm-route-map.conf.example`（主 map 加两行 GET）
- Test: `tests/farm/test_bases_postgres.py`（新）、`tests/farm/test_alert_nginx_routes.py`（加两条路由的断言）

**Interfaces:**
- Consumes: `place_boxes.cancelled`、`device_board.devices(tx)`。
- Produces:

```text
GET /organizations/{id}/bases → {"items": [Base]}，含已停用的
Base = {station_id, station_code, name, status, version, province, city, district, address_detail,
        pond_count, field_count, boxes: {total, attention} | null}
GET /organizations/{id}/bases/{station_id} → Base + {latitude, longitude, remote_monitoring, whole_station,
        groups: [{group_id, name, status, version, can_add}], units: [Unit], weather_sources: int}
Unit = {unit_id, group_id, unit_type, name, code, area_value, area_unit, status, version,
        raising: str | null, crop_code, crop_name, soil_texture, field_capacity_pct, profile_version,
        cycle_open: bool, boxes: [{gateway_id, name, label, attention}] | null}
```

- 口径：`pond_count`、`field_count` 只数在用的 `POND`、`FIELD`；`boxes.total` 是装在塘和地块里的盒子数；一台盒子自己或它任一探头的 `board_status` 不是 `NORMAL`，就算要处理；`label` 取 `link_state_label`，没有就取 `data_status_label`，盒子正常但探头有问题时取最严重那只探头的（顺序照 `device_board.STATUS_ORDER`）；`cancelled` 的盒子不列。没有看设备权限的人，`boxes` 是 `null`。`whole_station` 表示这个人的范围包含整个基地；不包含的人 `groups` 只给自己范围里的组（没有塘的也给）和看得到的塘所在的组。`can_add` 表示这个人的范围包含这个组，能在里面建塘和地块。

- [ ] **Step 1: 写失败的测试**

```python
def test_owner_sees_places_and_box_state(scene):
    base = by_id(data(scene.owner.get(path("/bases"))), scene.station)
    assert (base["pond_count"], base["field_count"]) == (2, 1)
    assert base["boxes"] == {"total": 2, "attention": 1}
    detail = data(scene.owner.get(path(f"/bases/{scene.station}")))
    assert unit(detail, "荔枝一区")["crop_name"] == "荔枝" and unit(detail, "1号塘")["raising"] == "南美白对虾"
    assert unit(detail, "1号塘")["boxes"][0]["attention"] is True and detail["whole_station"] is True

def test_group_member_sees_only_own_ponds(scene):
    detail = data(scene.group_member.get(path(f"/bases/{scene.station}")))
    assert [u["name"] for u in detail["units"]] == ["1号塘"] and detail["whole_station"] is False
    assert len(detail["groups"]) == 1
    assert by_id(data(scene.group_member.get(path("/bases"))), scene.station)["boxes"]["total"] == 1

def test_member_of_an_empty_group_can_reach_it(scene):
    detail = data(scene.empty_group_member.get(path(f"/bases/{scene.station}")))
    assert [(g["name"], g["can_add"]) for g in detail["groups"]] == [("空组", True)] and detail["units"] == []

def test_unreachable_bases_are_not_found(scene):
    assert scene.group_member.get(path(f"/bases/{scene.other_station}")).status_code == 404
    assert scene.owner.get(path(f"/bases/{scene.foreign_station}")).status_code == 404
    assert scene.insurer.get(path("/bases")).status_code == 404

def test_member_without_device_permission_gets_no_box_state(scene):
    assert by_id(data(scene.no_device.get(path("/bases"))), scene.station)["boxes"] is None
```

- [ ] **Step 2: 运行，确认失败。** `uv run pytest tests/farm/test_bases_postgres.py tests/farm/test_alert_nginx_routes.py -q` → FAIL（404、缺路由）。
- [ ] **Step 3: 实现** `bases.listing(tx) -> dict` 和 `bases.detail(tx, station_id) -> dict`。要有 `structure.station.read` 或 `structure.unit.read` 之一。能看到的基地 = `scope_sql("station")` 的基地、`scope_sql("group")` 的组所在的基地（有 `structure.group.read` 时）、`scope_sql("unit")` 的单元所在的基地。养什么用 `pond_board.py:78-80` 的子查询，只看 `unit_cycles.state='OPEN'`。`device_board.devices(tx)` 每个请求只调一次，有 `collection.read` 或 `iot.telemetry.read` 才调。
- [ ] **Step 4: 运行测试** → PASS。
- [ ] **Step 5: 提交** `feat(farm): 基地列表和基地详情接口`

### Task 6: 顶栏选公司

**Files:**
- Create: `admin-web/src/companySelection.ts`、`admin-web/src/CompanyScope.tsx`、`admin-web/src/companySelection.test.tsx`
- Modify: `admin-web/src/AdminTopbar.tsx:76-150`、`companyContext.ts:85-150`、`App.tsx:434-460,512,613-668`
- Test: 上面新测试；改 `AdminTopbar.test.tsx`、`App.topbar.test.tsx`、`App.companyAccess.test.tsx`

**Interfaces:**
- Produces（`companySelection.ts`）:

```ts
export type MyCompany = { organization_id: string; name: string }
export function useMyCompanies(): { state: 'loading' | 'ready' | 'failed'; companies: readonly MyCompany[]; reload: () => void }
export function pickCompany(companies: readonly MyCompany[], requested: string, remembered: string | null): string
export function useSelectedCompanyId(): string            // 地址栏 company_id，随切换和前进后退更新
export function switchCompany(id: string, userId?: string): boolean  // 有没保存的先问；取消返回 false
export function useUnsavedGuard(dirty: boolean): void
export const CompanyIdContext: React.Context<string>
export function resetCompanySelection(): void             // 登出、换账号
```

- Produces: `<CompanyScope>{children}</CompanyScope>`：读公司时显示读取中，读不到显示重试，一家都没有显示“还没有加入任何公司”，否则提供 `CompanyIdContext`，并以公司编号作 key 重新挂载子页面。
- 本机记忆的键：`huahai.admin.company.<userId>`。切公司时去掉地址栏的 `base_id`、`station_id`、`unit_id`、`gateway_id`、`people_member_id`、`quality-report`、`device_station`、`device_pond`。问句：“还有没保存的内容，确定切换公司吗？”

- [ ] **Step 1: 写失败的测试**

```ts
it('地址栏的公司优先，其次上次用的，再次第一家；不属于自己的不认', () => {
  expect(pickCompany([a, b], b.organization_id, a.organization_id)).toBe(b.organization_id)
  expect(pickCompany([a, b], '', b.organization_id)).toBe(b.organization_id)
  expect(pickCompany([a, b], 'other', null)).toBe(a.organization_id)
  expect(pickCompany([], 'other', 'other')).toBe('')
})
it('一家公司只显示名字，多家是下拉框，平台页面固定“全部公司”', ...)
  // 一家：没有 combobox，有“甲水产公司”；多家：combobox 可选；organizations 页：值是“全部公司”且 disabled
it('切公司：写地址栏、记住、去掉旧基地参数、页面重新挂载', ...)
  // company_id=orgB，没有 base_id、station_id；localStorage 是 orgB；子组件挂载次数 2
it('有没保存的内容时先问，取消就不切', ...)
  // confirm 返回 false → switchCompany 返回 false，company_id 仍是 orgA，子组件没有重新挂载
it('只有 station_id 的旧链接选到那个基地所属的公司', async () => {
  remember(orgA); window.history.replaceState(null, '', `/?workspace=telemetry&station_id=${sB}`)
  render(<App />)
  expect(await screen.findByRole('combobox', { name: '公司' })).toHaveValue(orgB)
})
it('基地下拉框只列顶栏公司的基地', ...)
  // telemetry 页、甲公司：选项只有“甲一基地”；切到乙公司后只有“乙一基地”，station_id=sB
```

- [ ] **Step 2: 运行，确认失败。** `cd admin-web && npx vitest run src/companySelection.test.tsx src/App.topbar.test.tsx` → FAIL。
- [ ] **Step 3: 实现。** `loadMyCompanies` 从 `AdminTopbar.tsx` 移到 `companySelection.ts`，平台人员也读；每次登录读一次，`OrganizationPage` 新建公司后 `reload()`。地址栏有 `station_id`、没有 `company_id`，且页面按基地取数时，`Shell` 先用 `data.stations` 里那个基地的公司；`add-box`、`add-probe` 等页面自己报出公司，之前不自动选。`Shell` 的 `stationSelect`、`defaultStation`、有塘基地的探测都只用这家公司的基地。`platformPages` 显示“全部公司”，不能选（`PLATFORM_CONTEXT` 改这四个字）。AI 额度细线仍跟着顶栏的公司。`App.tsx` 里重复四次的“不需要管理数据的页面”数组收成一个 `companyShellPages`。
- [ ] **Step 4: 运行测试**，再加 `src/AdminTopbar.test.tsx src/App.companyAccess.test.tsx src/App.stationMetadata.test.tsx` 和 `npm run typecheck` → PASS。
- [ ] **Step 5: 提交** `feat(admin-web): 顶栏选公司`

### Task 7: 各页面跟顶栏走

**Files:**
- Modify: `admin-web/src/pondBoard/useFarmCompany.ts`、`pondBoard/PondBoardWorkspace.tsx:119-136`、`deviceBoard/DeviceBoardWorkspace.tsx:304-311`、`alerts/AlertList.tsx:183-203`、`alerts/AlertSettings.tsx:376-414`、`peopleBoard/PeopleWorkspace.tsx:168-174`、`company/CompanySettingsPage.tsx:81-87`、`aiMembership/AiMembershipPage.tsx:77-83`、`FarmWorkspace.tsx:690-720,926`、`deviceBoard/InstallWizard.tsx:261-320`、`deviceBoard/AddProbeGuide.tsx:149-190,382,449`、`App.tsx`（这些页面包进 `CompanyScope`）
- Test: 改这些页面现有测试里选公司的步骤；新增 `admin-web/src/CompanyPages.test.tsx`

**Interfaces:**
- Consumes: `CompanyIdContext`、`useUnsavedGuard`。
- Produces: `useFarmCompany(local?) -> { client, org, bootstrap, error, setError, permissions }`，不再给 `companies` 和 `choose`；公司取 `CompanyIdContext`，没有时取地址栏。本地演练（`local`）照旧自己读公司列表，用第一家。

- [ ] **Step 1: 写失败的测试**

```tsx
it.each(['ponds', 'devices', 'alerts', 'alert-settings', 'people', 'company-settings', 'ai-membership', 'farm'])(
  '%s：页面里没有公司下拉框，换公司后读新公司的数据', async page => {
    renderApp(page, orgA)
    const main = await screen.findByRole('main')
    expect(within(main).queryByRole('combobox', { name: '公司' })).toBeNull()
    fireEvent.change(screen.getByRole('combobox', { name: '公司' }), { target: { value: orgB } })
    await waitFor(() => expect(requestedPaths().some(p => p.startsWith(`/organizations/${orgB}/`))).toBe(true))
  })
it('换公司时旧公司的在途请求晚回来，不改顶栏、地址栏和页面', ...)
  // 预警页，甲公司的 bootstrap 挂起 → 顶栏切到乙 → 甲再返回：顶栏、company_id、页面数据都还是乙
it('加盒子只列顶栏公司的基地；换公司回到设备中心', ...)
  // 基地选项只有“甲一基地”；切到 orgB 后 workspace=devices
```

- [ ] **Step 2: 运行，确认失败。** `npx vitest run src/CompanyPages.test.tsx` → FAIL（页面里还有公司下拉框）。
- [ ] **Step 3: 实现。** 去掉各页的公司下拉框和“请先选择公司”“还没有加入任何公司”（由 `CompanyScope` 统一显示）；公司名改取 `bootstrap.organization.name`。`AlertSettings`、`FarmWorkspace`（`workspaceLocked`）、AI 会员办理面板、加盒子和加探头进行中，接上 `useUnsavedGuard`。保留 `FARM_COMPANY_EVENT`，侧栏红点照旧用它。`useFarmCompany` 和 `FarmWorkspace` 卸载或换公司后，过期的结果不得写地址栏、不得派发事件。
- [ ] **Step 4: 运行** 受影响页面的测试和 `npm run typecheck` → PASS。
- [ ] **Step 5: 提交** `feat(admin-web): 各页面的公司跟着顶栏`

### Task 8: 基地列表和新建基地

**Files:**
- Create: `admin-web/src/places/places.api.ts`、`PlacesWorkspace.tsx`、`BaseList.tsx`、`BaseDrawer.tsx`、`places.css`、`Places.test.tsx`
- Modify: `admin-web/src/App.tsx:572-577,613-614`（`stations` 页换成 `PlacesWorkspace`，放进 `CompanyScope`；“首次建档”里的基地表换成“去建基地”按钮）、`stationScope.tsx:10`（去掉 `stations`）、`companyContext.ts`（`companyPages` 加 `stations`）、`StationLocationPicker.tsx`（加 `autoCenter`）

**Interfaces:**
- Consumes: Task 5 的 `Base`；Task 2 的 `POST /stations`；`useFarmCompany`、`useUnsavedGuard`。
- Produces（`places.api.ts`）: `type Base`、`type BaseDetail`、`type Unit`（字段同 Task 5）；`placesApi.bases(client, org)`、`.base(client, org, stationId)`、`.createBase(payload, key)`、`.patchBase(code, version, payload, key)`、`.setBaseStatus(code, version, 'ACTIVE'|'INACTIVE', key)`。
- Produces: `openBase(stationId: string | null): void`，基地页地址是 `?workspace=stations&company_id=…&base_id=…`，去掉 `base_id` 就是列表。用 `base_id`，不用 `station_id`，因为侧栏链接会自动带 `station_id`。
- Produces: `<BaseDrawer base={BaseDetail | null} org={{ id, name }} onSaved={(stationId) => void} onClose />`，新建和“名称和位置”共用。
- Produces: `useCommand<T>(send: (key: string) => Promise<T>)`：结果不明时留住同一个编号重试，明确失败才换新编号。

- [ ] **Step 1: 写失败的测试**

```tsx
it('一行一个基地：地址、几口塘几块地、设备情况；点一行进基地页', ...)
  // '2 口塘 · 1 块地'，'1 台要处理'、'正常'、'没有设备'；boxes 为 null 时不显示设备情况；点后 base_id=该基地
it('按名称和地址搜索；已停用的收在底部', ...)
  // 搜“江城”只剩一行；停用的不在主列表，点“看已停用的基地（1）”后出现
it('新建基地：选完地区自动定位，保存后直接进这个基地', async () => {
  // 请求体：organization_id=顶栏公司，station_type='MIXED'，坐标=地区中心，带 remote_monitoring
  expect(new URLSearchParams(location.search).get('base_id')).toBe(created.station_id)
})
it('区域图都读不出来也能建：不带坐标', async () => {
  loadRegionMap.mockRejectedValue(new Error('REGION_UNAVAILABLE'))   // 区、市、省各试一次
  expect(body).not.toHaveProperty('latitude'); expect(loadRegionMap).toHaveBeenCalledTimes(3)
})
it('网断后再点保存用同一个编号', ...)
  // 第一次 NETWORK_UNAVAILABLE，第二次成功：两次 idempotencyKey 相同，请求体相同
it('没有“基地设置”权限的人看不到“新建基地”', ...)
  // 这家公司的权限里没有 POST /stations → 没有这个按钮
```

- [ ] **Step 2: 运行，确认失败。** `npx vitest run src/places` → FAIL。
- [ ] **Step 3: 实现。** 照样稿的基地列表和抽屉。公司名取 `useFarmCompany` 的 `bootstrap.organization.name`，不依赖 `data.organizations`（没有公司查看权限的人那里是空的）。保存时 `NETWORK`、5xx、`SERIALIZATION_CONFLICT`、`DATABASE_OPERATION_REJECTED`、`IDEMPOTENCY_REQUEST_IN_PROGRESS` 都算结果不明：锁住内容，用同一个编号重试（照 `GatewayStationCreate.tsx` 的 `uncertainResult`）。必填只有基地名称和地区；详细地址选填；公司只显示不选；地图上的“使用区域定位（待核验）”在这个抽屉里不再需要点。
- [ ] **Step 4: 运行测试**，再加 `src/App.test.tsx src/App.stationMetadata.test.tsx src/AssetWorkspace.test.tsx` 和 `npm run typecheck` → PASS。`AssetWorkspace` 的基地分支先留着，第 4 步随旧页面一起删。
- [ ] **Step 5: 提交** `feat(admin-web): 基地列表和新建基地`

### Task 9: 基地页

**Files:**
- Create: `admin-web/src/places/BasePage.tsx`、`UnitDrawer.tsx`、`GroupsDrawer.tsx`、`BasePage.test.tsx`
- Modify: `admin-web/src/places/places.api.ts`、`PlacesWorkspace.tsx`、`places.css`

**Interfaces:**
- Consumes: Task 3 的建单元字段、Task 4 的 `UNIT_BOX_INSTALLED`、Task 8 的全部。
- Produces（`places.api.ts` 增加）: `.createUnit`、`.patchUnit`、`.saveField`（`PUT …/field-profile`）、`.moveUnit`（`POST …/group-moves`）、`.createGroup`、`.renameGroup`，都走现有接口。

- [ ] **Step 1: 写失败的测试**

```tsx
it('空基地先问建什么；建第一口塘不出现分组', async () => {
  expect(screen.getByRole('heading', { name: '这个基地先建什么？' }))
  // 点“塘”→ 填塘号 1、面积 5 → 请求体有 station_id、没有 group_id；之后列表里有 1 号塘和“加盒子”
})
it('新建地块一次请求带作物和土壤', ...)
  // 只发一次 POST /units，含 unit_type='FIELD'、crop_code、soil_texture、field_capacity_pct
it('每行按盒子显示：没有盒子是“加盒子”，有盒子显示状态；两台各一条', ...)
  // 加盒子地址：workspace=add-box + company_id + station_id + unit_id
it('两个以上分组才显示分组；换组走调组接口；没有调组权限只能看', ...)
  // 一个组：没有“分组”字样；两个组：每行有组名，改分组发 POST …/group-moves；无 move_group 时下拉框 disabled
it('修改不问原因，提交“在基地页修改”', ...)
  // 没有“修改原因”输入框；PATCH 请求体 reason='在基地页修改'，expected_version=当前版本
it('停用：在养的塘先提醒；装着盒子时显示服务端的话；停用后能恢复', ...)
  // 确认框含“这口塘还在养”；409 显示“这里还装着盒子，请先拆回或换到别的地方”；'看已停用的（1）' → 恢复
it('刚建好但没启用：显示“还没启用”，“再试一次”只启用不重建', ...)
  // 点后只发 POST /stations/{code}/transition，没有再发 POST /stations
it('只分到一个塘组的人：没有名称和位置、停用基地、分组；新建塘带自己的 group_id', ...)
  // whole_station=false：更多菜单里没有这三项；新建塘请求体 group_id=自己的组，没有 station_id；
  // 没有 can_add 的组（只分到一口塘的人）不显示“新建塘”
```

- [ ] **Step 2: 运行，确认失败。** `npx vitest run src/places` → FAIL。
- [ ] **Step 3: 实现。** 照设计稿 8.2 节和样稿。补充这几条设计稿没写死的：
  - 按钮各看各的权限：建塘 `structure.unit.create`，改和停用 `structure.unit.update`，建组和改组名 `structure.group.create`、`structure.group.update`，换组 `structure.unit.move_group`，加盒子 `adminPageAllowed('add-box')`，名称和位置、停用基地看后台 `station:update`。改基地另外要求 `whole_station`。
  - 塘名默认“N号塘”，规则照 `FarmUnitRegistry.tsx` 的 `save()`。单位默认“亩”。
  - 地块改作物是第二个请求；前一个成功、后一个失败时抽屉不关，显示“作物还没保存”，再点只发没成功的那个。
  - 有盒子时，状态那句话点了去设备中心并筛到这口塘（`device_pond`）。盒子页在第 2 步。
  - 气象站：已有气象来源时显示“气象站”一段；更多菜单里的“气象站”打开现有的 `StationWeatherSources`。“加气象站”的新流程在第 3 步。
  - 基地是停用或还没启用时，不显示“新建塘”“新建地块”“加盒子”。
  - 没有坐标时，抬头下显示“还没有地图位置”和“去选”。
  - 停用基地被拒（`STATION_ACTIVE_GATEWAYS_PRESENT`）时显示：“这个基地名下还有盒子，暂时不能停用。”`MAINTENANCE` 按“已停用”显示。
  - 停用基地前先看基地详情：任何一口塘或一块地（含已停用的）里还有盒子，就直接显示同一句话，不发请求。数据库现在只拦已激活的盒子，刚登记还没上线的不拦，第 4 步再改。看不到设备（`boxes` 为 null）时照常发请求，由服务端决定。`STATION_ACTIVE_SENSORS_PRESENT` 显示：“这个基地还有在用的探头登记，暂时不能停用。”
  - 接口里地块的类型是 `FIELD`；停用基地的请求体是 `{version, target_status}`。
  - 更多菜单加“卫星监测范围”（有坐标、`station:update`、`whole_station`、基地在用时才有）：用现有 `StationLocationPicker` 的 `monitoring`、`onMonitoringChange`、`canConfirm`（只有平台人员能勾“确认归属”），只提交 `remote_monitoring`，保存前用 `validMonitoring` 检查。旧基地页换掉后，平台人员只能从这里确认归属；不确认客户看不到遥感结果。补一条测试：平台人员确认归属时请求体只有 `remote_monitoring` 和版本；公司负责人看不到确认项。
  - 改基地（名称和位置、卫星监测范围、停用/恢复、“再试一次”启用）的后端接口不是幂等的：第一次其实存上了、回应丢了，再点会得到 `VERSION_CONFLICT`。碰到版本冲突时重读这个基地：要改的内容已经是想要的样子，就当成功；不是，就换成新版本并提示“别人刚改过，请核对后再保存”。不能让抽屉一直拿旧版本重试。补一条测试。
  - 改基地权限的测试补在这里：没有 `station:update` 的人，更多菜单里没有名称和位置、卫星监测范围、停用基地。
- [ ] **Step 4: 运行测试和** `npm run typecheck` → PASS。
- [ ] **Step 5: 提交** `feat(admin-web): 基地页`

### Task 10: 菜单、文档、验收

**Files:**
- Modify: `admin-web/src/FarmWorkspace.tsx:50`（“基地与生产单元”改名“高级：分组与采样位置”，以及引用这个名字的测试）、`docs/plans/DEVICE_MANAGEMENT_REDESIGN_DESIGN_20261216.md`（进度）、`docs/README.md`、`docs/DEPLOYMENT.md`（迁移 133 和两条 nginx 路由）
- Create: `docs/plans/DEVICE_MANAGEMENT_STEP1_ACCEPTANCE_20261216.md`

- [ ] **Step 1: 改菜单名**，运行 `npx vitest run src/FarmWorkspace.test.tsx src/FarmUnitRegistry.parent-sync.test.tsx src/FarmStructurePreviewFlow.test.tsx` → PASS。
- [ ] **Step 2: 全量构建。** `npm run build:api` 和 `uv run ruff check src tests` → 都通过。
- [ ] **Step 3: 本地整套走一遍**（测试库 + 本地后端 + `npm run dev:farm`），截图进验收记录：
  1. 平台人员、公司负责人各从零做一遍：新建基地 → 建塘 → 建地块 → 点加盒子，向导里公司、基地、塘都已带好。全程没有“管理组”“启用”。
  2. 换公司后，基地、设备、塘总览、预警、人员都是新公司的；改地址栏打开别家基地，显示没有。
  3. 两个窗口同时在空基地建塘，只有一个分组。
  4. 停用装着盒子的塘被拒绝；停用空塘再恢复。
  5. 场长、设备员、养殖员各登录一次，按钮和设计稿第 11 节一致；没有权限时直接调接口被拒绝。
  6. 手机宽度下基地列表和基地页能完整操作。
  7. 小程序的设备列表、报修、换塘、建地块照常。
- [ ] **Step 4: 写验收记录，提交** `docs(device): 第 1 步验收记录`，停掉测试库和本地服务。

## 合并和上线（逐项要用户同意）

1. 全分支终审（含安全审查）通过、CI 通过后，请用户同意合并。
2. 上线顺序：备份数据库 → 迁移 133 → 后端 → 边缘和中继两层 nginx 各加两条 GET、分别 `nginx -t` 后 reload → 网页。先发网页会读不到基地。
3. 退回：网页和后端用 `scripts/release/deploy.py rollback`；迁移 133 用回退脚本，只换回三个函数，不动数据。退回后新建的基地、塘和“默认分组”都照常能用。
