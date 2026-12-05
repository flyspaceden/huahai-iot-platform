"""平台后台承保基地 AI 分析报告接口（只测主流程与权限）。

内存仓库 + 假存储：只平台超管、Idempotency-Key、保险期日期先校验再进库、
授权/报告必须属于路径里的保险公司、固定路径不被 /organizations/{id} 吃掉、错误码映射。
数据库函数本身由迁移 078 / 080 的数据库测试覆盖。"""

import uuid

import pytest
from fastapi.testclient import TestClient

from huahai_iot_admin.api import AdminSettings, create_admin_app
from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.models import AdminUser, SystemRole
from huahai_iot_admin.permission_routes import route_permission
from huahai_iot_admin.repository import InMemoryAdminRepository
from huahai_iot_admin.security import hash_admin_password

ORIGIN = "https://ai-report-admin.test"
P = "/api/iot/admin/v1"
PASSWORD = "local-test-ai-report-admin-password"
ORG = "11111111-2222-4333-8444-555555555555"
I = "22222222-3333-4444-8555-666666666666"
OTHER_INSURER = "44444444-5555-4666-8777-888888888888"
G = "66666666-7777-4888-8999-aaaaaaaaaaaa"
R = "77777777-8888-4999-8aaa-bbbbbbbbbbbb"

WRITES = {"insurer_grant_set_insured", "insurer_ai_report_regenerate", "company_ai_report_access_set"}


class FakeRepo(InMemoryAdminRepository):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = []
        self.fail_with = None

    def _record(self, name, *args):
        self.calls.append((name, args))
        if self.fail_with and name in WRITES:
            raise MetadataRepositoryError(409, self.fail_with, "db")

    # 授权 G、报告 R 只属于保险公司 I。
    def insurer_ai_report_list(self, insurer_id):
        self._record("insurer_ai_report_list", insurer_id)
        if insurer_id != I:
            return {"grants": [], "reports": []}
        return {
            "grants": [{"grant_id": G, "organization_name": "示例养殖公司", "insured_from": None,
                        "insured_until": None, "status": "ACTIVE", "valid_until": "2027-11-30"}],
            "reports": [{"report_id": R, "grant_id": G, "organization_name": "示例养殖公司",
                         "station_name": "示例基地", "kind": "MONTH", "index": 1,
                         "period_start": "2026-11-17", "period_end": "2026-12-16", "state": "READY",
                         "latest_version": 1, "generated_at": None, "job_status": None, "job_error": None,
                         "has_company_version": True}],
        }

    def insurer_grant_set_insured(self, grant_id, insured_from, insured_until, command_value):
        self._record("insurer_grant_set_insured", grant_id, insured_from, insured_until, command_value)
        return {"grant_id": grant_id, "insured_from": insured_from, "insured_until": insured_until}

    def insurer_ai_report_regenerate(self, report_id, command_value):
        self._record("insurer_ai_report_regenerate", report_id, command_value)
        return {"report_id": report_id, "state": "PENDING", "job_id": str(uuid.uuid4())}

    def company_ai_report_access_list(self):
        self._record("company_ai_report_access_list")
        return {"items": [{"organization_id": ORG, "enabled": True, "version": 1, "updated_at": None}]}

    def company_ai_report_access_set(self, organization_id, enabled, expected_version, reason, command_value):
        self._record("company_ai_report_access_set", organization_id, enabled, expected_version, reason,
                     command_value)
        return {"organization_id": organization_id, "enabled": enabled, "version": expected_version + 1,
                "updated_at": None}


def build():
    password_hash = hash_admin_password(PASSWORD)
    users = [
        AdminUser(
            "platform", "platform", "平台超管", password_hash, frozenset({SystemRole.PLATFORM_SUPER_ADMIN}),
        ),
        AdminUser(
            "company", "company", "公司管理员", password_hash,
            frozenset({SystemRole.ORG_ADMIN}), organization_scopes=frozenset({ORG}),
        ),
        AdminUser(
            "viewer", "viewer", "查看员", password_hash,
            frozenset({SystemRole.VIEWER}), organization_scopes=frozenset({ORG}),
        ),
    ]
    repo = FakeRepo(users=users)
    app = create_admin_app(
        repository=repo, settings=AdminSettings(allowed_origins=frozenset({ORIGIN}), require_login_mfa=False)
    )
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), repo


def login(client, name):
    response = client.post(P + "/auth/login", json={"login_name": name, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["data"]["csrf_token"]


def headers(csrf, key="key-1"):
    value = {"X-CSRF-Token": csrf}
    if key:
        value["Idempotency-Key"] = key
    return value


PERIOD = {"insured_from": "2026-11-17", "insured_until": "2027-11-16"}
ACCESS = {"enabled": True, "expected_version": 0, "reason": "试用开通"}
ROUTES = [
    ("GET", f"{P}/insurers/{I}/ai-reports", None),
    ("PUT", f"{P}/insurers/{I}/grants/{G}/insured-period", PERIOD),
    ("POST", f"{P}/insurers/{I}/ai-reports/{R}/regenerate", None),
    ("GET", f"{P}/organizations/ai-report-access", None),
    ("PUT", f"{P}/organizations/{ORG}/ai-report-access", ACCESS),
]


@pytest.mark.parametrize("name", ["viewer", "company"])
def test_everything_is_platform_only(name):
    client, repo = build()
    with client:
        csrf = login(client, name)
        for method, path, body in ROUTES:
            response = client.request(method, path, json=body, headers=headers(csrf))
            assert response.status_code == 403, (path, response.text)
            assert response.json()["error"]["reason_code"] == "ROLE_FORBIDDEN"
    assert repo.calls == []


def test_writes_require_idempotency_key():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        for method, path, body in ROUTES:
            if method == "GET":
                continue
            response = client.request(method, path, json=body, headers=headers(csrf, key=None))
            assert response.status_code == 428, (path, response.text)
    assert repo.calls == []


def test_set_insured_period_validates_and_calls_the_rpc():
    client, repo = build()
    path = f"{P}/insurers/{I}/grants/{G}/insured-period"
    with client:
        csrf = login(client, "platform")
        for bad in (
            {"insured_from": "2027-01-01", "insured_until": "2026-01-01"},   # 结束早于开始
            {"insured_from": "2026/11/17", "insured_until": "2027-11-16"},   # 格式不对
            {"insured_from": "2026-02-30", "insured_until": "2027-11-16"},   # 不存在的日期
            {"insured_from": "2026-11-17"},                                   # 缺字段
            {**PERIOD, "note": "多余字段"},                                    # extra=forbid
        ):
            response = client.put(path, json=bad, headers=headers(csrf))
            assert response.status_code == 422, (bad, response.text)
        assert repo.calls == []

        ok = client.put(path, json=PERIOD, headers=headers(csrf))
        assert ok.status_code == 200, ok.text
        assert ok.json()["data"] == {"grant_id": G, **PERIOD}
        # 同一天开始和结束也允许（结束不早于开始）
        same = client.put(path, json={"insured_from": "2026-11-17", "insured_until": "2026-11-17"},
                          headers=headers(csrf, "key-2"))
        assert same.status_code == 200, same.text
    writes = [args for name, args in repo.calls if name == "insurer_grant_set_insured"]
    grant_id, insured_from, insured_until, command = writes[0]
    assert (grant_id, insured_from, insured_until) == (G, "2026-11-17", "2027-11-16")
    assert uuid.UUID(command["command_id"]) and command["audit_event"]["trace_id"] == command["command_id"]
    assert command["audit_event"]["action"] == "insurer.grant.insured"


def test_grant_and_report_must_belong_to_insurer_in_path():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        period = client.put(f"{P}/insurers/{OTHER_INSURER}/grants/{G}/insured-period", json=PERIOD,
                            headers=headers(csrf))
        regen = client.post(f"{P}/insurers/{OTHER_INSURER}/ai-reports/{R}/regenerate", headers=headers(csrf))
        # 报告编号放进授权的位置、授权编号放进报告的位置，也都找不到
        swapped = client.post(f"{P}/insurers/{I}/ai-reports/{G}/regenerate", headers=headers(csrf, "k3"))
        for response in (period, regen, swapped):
            assert response.status_code == 404, response.text
            assert response.json()["error"]["reason_code"] == "RESOURCE_NOT_FOUND"
    assert not [call for call in repo.calls if call[0] in WRITES]


def test_company_switch_and_regenerate():
    client, repo = build()
    with client:
        csrf = login(client, "platform")
        r = client.put(f"{P}/organizations/{ORG}/ai-report-access", json=ACCESS, headers=headers(csrf))
        assert r.status_code == 200, r.text
        regen = client.post(f"{P}/insurers/{I}/ai-reports/{R}/regenerate", headers=headers(csrf, "key-2"))
        assert regen.status_code == 200, regen.text
        assert regen.json()["data"]["state"] == "PENDING"
        listed = client.get(f"{P}/insurers/{I}/ai-reports")
        assert listed.status_code == 200, listed.text
        assert listed.json()["data"].keys() >= {"grants", "reports"}
        # 固定路径没有被 GET /organizations/{organization_id} 吃掉
        access = client.get(f"{P}/organizations/ai-report-access")
        assert access.status_code == 200, access.text
        assert access.json()["data"]["items"][0]["organization_id"] == ORG
    [(organization_id, enabled, version, reason, command)] = [
        args for name, args in repo.calls if name == "company_ai_report_access_set"
    ]
    assert (organization_id, enabled, version, reason) == (ORG, True, 0, "试用开通")
    assert command["audit_event"]["action"] == "company.ai_report_access.update"
    [(report_id, _command)] = [args for name, args in repo.calls if name == "insurer_ai_report_regenerate"]
    assert report_id == R


def test_company_access_body_is_validated_before_db():
    client, repo = build()
    path = f"{P}/organizations/{ORG}/ai-report-access"
    with client:
        csrf = login(client, "platform")
        for bad in (
            {**ACCESS, "reason": "   "},
            {**ACCESS, "reason": "长" * 201},
            {**ACCESS, "expected_version": -1},
            {**ACCESS, "enabled": "true"},       # 严格布尔
            {"enabled": True, "expected_version": 0},
            {**ACCESS, "extra": 1},
        ):
            response = client.put(path, json=bad, headers=headers(csrf))
            assert response.status_code == 422, (bad, response.text)
        assert client.put(f"{P}/organizations/not-a-uuid/ai-report-access", json=ACCESS,
                          headers=headers(csrf)).status_code == 422
    assert repo.calls == []


@pytest.mark.parametrize(("reason_code", "status"), [
    ("SETTING_UNCHANGED", 409),     # 关闭一家本来就没开通（没有记录）的公司
    ("VERSION_CONFLICT", 409),
    ("CONFLICT", 409),
])
def test_database_errors_are_mapped(reason_code, status):
    client, repo = build()
    repo.fail_with = reason_code
    with client:
        csrf = login(client, "platform")
        off = client.put(f"{P}/organizations/{ORG}/ai-report-access",
                         json={"enabled": False, "expected_version": 0, "reason": "停用"}, headers=headers(csrf))
        assert off.status_code == status, off.text
        assert off.json()["error"]["reason_code"] == reason_code
        regen = client.post(f"{P}/insurers/{I}/ai-reports/{R}/regenerate", headers=headers(csrf, "key-2"))
        assert regen.status_code == status and regen.json()["error"]["reason_code"] == reason_code


def test_route_permission_registered():
    assert route_permission(P + f"/insurers/{I}/ai-reports", "GET").code == "surface.backend.access"
    assert route_permission(P + "/organizations/ai-report-access", "GET").code == "surface.backend.access"
    assert route_permission(P + f"/organizations/{ORG}/ai-report-access", "PUT").code == "surface.backend.access"
    # 其他公司路径不受影响
    assert route_permission(P + f"/organizations/{ORG}", "GET").code == "organization:read"


def test_postgres_store_calls_the_fixed_functions():
    from huahai_iot_admin.ai_report_admin import PostgresAiReportAdminStore

    class Repo:
        def __init__(self):
            self.statements = []

        def _protected_rpc(self, action, statement, params, *, write=False):
            self.statements.append((action, statement, params, write))
            return {}

    repo = Repo()
    store = PostgresAiReportAdminStore(repo)
    store.insurer_ai_report_list(I)
    store.insurer_grant_set_insured(G, "2026-11-17", "2027-11-16", {"command_id": "c"})
    store.insurer_ai_report_regenerate(R, {"command_id": "c"})
    store.company_ai_report_access_list()
    store.company_ai_report_access_set(ORG, False, 2, "停用", {"command_id": "c"})
    names = [statement.split("admin_rpc.")[1].split("(")[0] for _a, statement, _p, _w in repo.statements]
    assert names == ["insurer_ai_report_list", "insurer_grant_set_insured", "insurer_ai_report_regenerate",
                     "company_ai_report_access_list", "company_ai_report_access_set"]
    assert [write for *_rest, write in repo.statements] == [False, True, True, False, True]
    assert {action for action, *_rest in repo.statements} == {"surface.backend.access"}
