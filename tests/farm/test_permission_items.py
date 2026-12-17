"""权限清单与职责默认（第三期 Task 1）：只测主要约定。"""

from collections import Counter

from huahai_iot_admin.function_permissions import PERMISSION_CATALOG as BACKEND_CATALOG
from huahai_iot_farm import permission_items as pi
from huahai_iot_farm.permissions import PERMISSION_CODES as FARM_CODES
from huahai_iot_farm.permissions import route_permission

BACKEND_CODES = {row["code"] for row in BACKEND_CATALOG}
PER_CATEGORY = {1: 8, 2: 9, 3: 5, 4: 6, 5: 8, 6: 6, 7: 6, 8: 8, 9: 4, 10: 7, 11: 6, 12: 5, 13: 3}
NOT_GRANTABLE_PREFIXES = ("members.", "company.directory.", "iam:", "audit:", "admin_job:")


def test_thirteen_categories_and_item_counts():
    assert [c[0] for c in pi.CATEGORIES] == list(range(1, 14))
    assert Counter(item.category for item in pi.ITEMS) == PER_CATEGORY
    assert len(pi.ITEM_KEYS) == len(pi.ITEMS)


def test_every_code_exists_in_its_catalog_and_nothing_platform_only():
    platform_only = {row["code"] for row in BACKEND_CATALOG if row["platform_only"]}
    for item in pi.ITEMS:
        assert set(item.farm_codes) <= FARM_CODES, item.key
        assert set(item.backend_codes) <= BACKEND_CODES, item.key
        assert not set(item.backend_codes) & platform_only, item.key
        for code in item.farm_codes + item.backend_codes:
            assert not code.startswith(NOT_GRANTABLE_PREFIXES), code
            assert code != "photos.manage_unarchived"
    farm, backend = pi.expand(pi.ITEM_KEYS)
    assert farm <= FARM_CODES and backend <= BACKEND_CODES
    assert pi.BASE_FARM_CODES <= FARM_CODES and pi.BASE_BACKEND_CODES <= BACKEND_CODES
    assert pi.BACKEND_READS <= BACKEND_CODES
    maker_checker = {row["code"] for row in BACKEND_CATALOG if row["maker_checker_required"]}
    assert maker_checker & {c for i in pi.ITEMS for c in i.backend_codes} == pi.MAKER_CHECKER_BACKEND


def test_new_farm_codes_are_in_catalog():
    assert {"iot.alerts.handle", "repairs.report", "inventory.reconcile"} <= FARM_CODES


def test_doing_brings_its_read():
    farm, backend = pi.expand({"feed"})
    assert {"production.feed", "production.read"} <= farm
    _, backend = pi.expand({"gateway_activate"})
    assert {"gateway:activate", "gateway:read", "change_request:read"} <= backend


def test_role_defaults():
    assert (
        set(pi.ROLE_DEFAULT_ITEMS)
        == set(pi.ROLE_CODES)
        == {"COMPANY_ADMIN", "MANAGER", "TECHNICIAN", "FARMER", "WAREHOUSE", "EQUIPMENT", "OBSERVER",
            "SCREEN_VIEWER"}
    )
    assert pi.ROLE_DEFAULT_ITEMS["OBSERVER"] == pi.VIEW_ITEMS and len(pi.VIEW_ITEMS) == 8
    farmer = pi.ROLE_DEFAULT_ITEMS["FARMER"]
    assert {"handle_alert", "repair", "feed"} <= farmer and "stock" not in farmer
    assert pi.ROLE_DEFAULT_ITEMS["COMPANY_ADMIN"] == pi.ITEM_KEYS
    for role, keys in pi.ROLE_DEFAULT_ITEMS.items():
        if role != "SCREEN_VIEWER":
            assert pi.VIEW_ITEMS <= keys <= pi.ITEM_KEYS, role
    assert "repair" not in pi.ROLE_DEFAULT_ITEMS["OBSERVER"]
    # 只看大屏：后台只有大屏两码（没有进电脑后台），农事侧只有基础读码
    assert pi.ROLE_DEFAULT_ITEMS["SCREEN_VIEWER"] == {"view_screen"}
    assert pi.role_codes("SCREEN_VIEWER") == (pi.BASE_FARM_CODES, {"screen:read", "surface.screen.access"})


def test_items_for_codes_round_trip():
    for keys in [*pi.ROLE_DEFAULT_ITEMS.values(), {"feed"}, {"gateway_activate", "stock"}]:
        assert pi.items_for_codes(*pi.expand(keys)) >= set(keys)


def test_audit_and_admin_job_are_platform_only():
    flags = {row["code"]: row["platform_only"] for row in BACKEND_CATALOG}
    assert all(flags[c] for c in ("audit:read", "audit:export", "admin_job:read", "admin_job:create"))


def test_kb_recognition_items_and_defaults():
    assert pi._BY_KEY["kb_recognition"].farm_codes == ("kb_recognition.create",)
    assert pi._BY_KEY["kb_recognition_review"].label == "判断识别结果"
    has = {r for r, items in pi.ROLE_DEFAULT_ITEMS.items() if "kb_recognition" in items}
    assert has == {"COMPANY_ADMIN", "MANAGER", "TECHNICIAN", "FARMER", "WAREHOUSE", "EQUIPMENT"}
    has = {r for r, items in pi.ROLE_DEFAULT_ITEMS.items() if "kb_recognition_review" in items}
    assert has == {"COMPANY_ADMIN", "MANAGER", "TECHNICIAN"}
    assert route_permission("/api/iot/farm/v1/organizations/x/kb-recognition-jobs", "POST") is None


def test_adding_and_moving_probes_can_read_and_save_the_box_settings():
    from huahai_iot_farm.permission_items import expand

    assert expand(["add_probe"])[1] >= {"sensor:create", "gateway:read", "sensor:read"}
    assert expand(["probe_move"]) == (
        frozenset({"collection.transfer", "collection.read"}),
        frozenset({"sensor:move", "gateway:read", "sensor:read"})
    )
