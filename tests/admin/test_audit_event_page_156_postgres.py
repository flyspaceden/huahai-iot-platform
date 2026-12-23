"""迁移 156：系统审计按页读。同一批记录、同样的条件，和原来“整表读出来再筛选”一条不差。
只连本机任务专用测试库，每个用例在事务内造数、最后回滚；迁移在事务里重新执行，库里是否已执行过都能跑。"""

import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_company_opening_postgres import DSN_FILE, platform_admin, tx
from test_role_backend_postgres import session
from test_station_create_owner_postgres import InTransaction

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AuditEventFilter
from huahai_iot_admin.postgres_repository import PostgresAdminRepository

NEXT = Path(__file__).resolve().parents[2] / "sql/baseline/next"
UP = NEXT / "156_audit_event_page.sql"
DOWN = NEXT / "rollback/156_audit_event_page_down.sql"
A, B, S1, S2 = (str(uuid4()) for _ in range(4))
START = datetime(2026, 12, 20, 15, 30, tzinfo=UTC)  # 北京时间 23:30，每条隔 20 分钟，跨过零点

pytestmark = pytest.mark.skipif(
    not DSN_FILE.exists(), reason="未起本机专用测试库（scripts/dev/live_test_db.sh up）"
)


def run_file(c, path):
    c.execute(re.sub(r"^(BEGIN|COMMIT);\s*$", "", path.read_text(), flags=re.M))


@pytest.fixture
def scene():
    with tx() as c:
        c.execute(
            "INSERT INTO iam.permissions(permission_code,resource,action) "
            "VALUES('audit:read','audit','read') ON CONFLICT DO NOTHING"
        )
        c.execute(
            "INSERT INTO iam.role_permissions(role_id,permission_id) SELECT r.role_id,p.permission_id "
            "FROM iam.roles r,iam.permissions p WHERE r.role_code='PLATFORM_SUPER_ADMIN' "
            "AND p.permission_code='audit:read' ON CONFLICT DO NOTHING"
        )
        run_file(c, UP)
        run_file(c, UP)  # 可重复执行
        actor = platform_admin(c)
        c.execute("SET LOCAL session_replication_role=replica")  # 公司、基地只用编号，不另建
        for n in range(90):
            c.execute(
                "INSERT INTO iam.security_audit_events(trace_id,actor_hint,action,target_hint,result,original_result,"
                "reason_code,occurred_at,organization_id,station_id) VALUES(%s,%s,%s,%s,'RECORDED',%s,%s,%s,%s,%s)",
                (
                    uuid4() if n % 4 else None,
                    [None, "Admin-One", "操作员"][n % 3],
                    ["auth.login", "station.create|/stations", "station.create", "a%_b"][n % 4],
                    [None, "/Api/塘_1", "50%"][n % 3],
                    ["SUCCESS", "DENIED", None, ""][n % 4],
                    ["OK", "SCOPE_FORBIDDEN"][n % 2],
                    START + timedelta(minutes=20 * (n // 2)),  # 两条一样的时间，次序要靠编号
                    [None, A, B][n % 3],
                    [None, S1, S2, S1][n % 4] if n % 3 else None,
                ),
            )
        c.execute("SET LOCAL session_replication_role=origin")
        repo = PostgresAdminRepository(connect_factory=lambda: InTransaction(c))
        repo.bind_session_context(session(c, actor))
        yield c, repo


EVERYTHING = AuditEventFilter(can_see_organization=lambda org: True, platform=True, stations=None)
CASES = {
    "不筛": {},
    "早的在前": {"oldest_first": True},
    "没给范围": {"platform": False, "can_see_organization": lambda org: False},
    "只看平台自己的": {"can_see_organization": lambda org: False},
    "只看一家公司": {"platform": False, "can_see_organization": lambda org: org == A},
    "受基地限制": {"stations": frozenset({S1})},
    "基地授权全到期": {"stations": frozenset()},
    "公司": {"organization_id": A},
    "看不到的公司": {"organization_id": B, "can_see_organization": lambda org: org == A},
    "基地": {"station_id": S2},
    "不是编号的公司": {"organization_id": "abc"},
    "带接口地址的动作": {"action": "station.create"},
    "动作连着地址": {"action": "station.create|/stations"},
    "结果": {"result": "DENIED"},
    "没记结果": {"result": "RECORDED"},
    "操作人": {"actor": "Admin-One"},
    "从哪天": {"date_from": date(2026, 12, 21)},
    "到哪天": {"date_to": date(2026, 12, 20)},
    "只看一天": {"date_from": date(2026, 12, 21), "date_to": date(2026, 12, 21)},
    "最早和最晚的日期": {"date_from": date.min, "date_to": date.max},
    "搜中文": {"q": "塘_1"},
    "搜索不分大小写": {"q": "aDMIN-oNE"},
    "搜百分号": {"q": "%"},
    "搜下划线": {"q": "%_"},
    "搜原因": {"q": "scope"},
    "搜不到": {"q": "没有这个"},
    "搜库里存不了的字符": {"q": "a\0b"},
    "几样一起": {"action": "station.create", "q": "OK", "date_from": date(2026, 12, 21), "organization_id": B, "oldest_first": True},
}


@pytest.mark.parametrize("name", CASES)
def test_page_equals_filtering_the_whole_table(scene, name):
    _, repo = scene
    wanted = replace(EVERYTHING, **CASES[name])
    whole = repo.list_audit_events()
    for limit, offset in ((50, 0), (7, 0), (7, 14), (200, 0), (50, 10_000_000)):
        assert repo.page_audit_events(wanted, limit=limit, offset=offset) == wanted.page(whole, limit, offset)


def test_cases_really_pick_something(scene):
    _, repo = scene
    empty = {"没给范围", "看不到的公司", "不是编号的公司", "动作连着地址", "搜不到", "搜库里存不了的字符"}
    found = {name for name in CASES if repo.page_audit_events(replace(EVERYTHING, **CASES[name]), limit=1, offset=0)[1]}
    assert set(CASES) - found == empty


def test_without_migration_reads_the_whole_table_as_before(scene):
    c, repo = scene
    wanted = replace(EVERYTHING, action="station.create")
    before = repo.page_audit_events(wanted, limit=7, offset=7)
    run_file(c, DOWN)
    run_file(c, DOWN)
    assert c.execute("SELECT count(*) FROM pg_proc WHERE proname IN "
                     "('page_audit_events','audit_event_organizations')").fetchone()[0] == 0
    assert repo.page_audit_events(wanted, limit=7, offset=7) == before


def test_functions_need_audit_permission_and_explicit_scope(scene):
    c, repo = scene
    calls = ("admin_rpc.audit_event_organizations()", "admin_rpc.page_audit_events('{\"platform\":true}',50,0)")
    for call in calls:
        with pytest.raises(psycopg.Error, match="ADMIN_TRANSACTION_CAPABILITY_REQUIRED"), InTransaction(c) as login:
            login.execute("SELECT " + call)  # 后台账号直接调，没有“查看审计”的授权
        for role in ("huahai_farm_runtime", "huahai_api"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), c.transaction():
                c.execute(f"SET LOCAL ROLE {role}")
                c.execute("SELECT " + call)
    page = "SELECT admin_rpc.page_audit_events(%s,%s,%s)"
    for scope in ({}, {"organizations": [A]}, {"organizations": None, "stations": None}):  # 范围没说全就不给
        assert repo._protected_rpc("audit.read", page, (Jsonb(scope), 50, 0)) == {"total": 0, "items": []}
    for limit, offset in ((0, 0), (201, 0), (None, 0), (50, -1)):
        with pytest.raises(MetadataRepositoryError):
            repo._protected_rpc("audit.read", page, (Jsonb({}), limit, offset))
