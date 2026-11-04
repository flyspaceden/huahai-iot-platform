"""仅显式独立克隆库：未加入申请人的受限姓名和未来复核任命取消。"""

from uuid import uuid4

import psycopg
from member_lifecycle_scene import rejoin_scene as rejoin_scene  # noqa: F401
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401


def test_request_list_names_pending_nonmember_without_exposing_foreign_request(rejoin_scene):
    ids, owner_file, client, base = rejoin_scene
    newcomer, foreign, request_id, foreign_id = (str(uuid4()) for _ in range(4))
    with psycopg.connect(owner_file.read_text().strip()) as c:
        for identity, name in ((newcomer, "本公司待加入的新员工"), (foreign, "其他公司的申请人")):
            c.execute("INSERT INTO farm.business_users(user_id,display_name) VALUES(%s,%s)", (identity, name))
        for request, company, identity in (
            (request_id, ids["org"], newcomer),
            (foreign_id, ids["other_org"], foreign),
        ):
            c.execute(
                "INSERT INTO "
                "farm.company_join_requests(request_id,organization_id,user_id,status) "
                "VALUES(%s,%s,%s,'PENDING')",
                (request, company, identity),
            )
    result = client.get(base + "/join-requests")
    assert result.status_code == 200, result.text
    rows = result.json()["data"]["items"]
    assert (
        next(row for row in rows if row["request_id"] == request_id)["display_name"] == "本公司待加入的新员工"
    )
    assert foreign_id not in {row["request_id"] for row in rows}
    assert all("openid" not in row and "phone" not in row for row in rows)


def test_cancel_future_reviewer_keeps_zero_interval_history_but_not_management_roster(rejoin_scene):
    ids, owner_file, client, base = rejoin_scene
    result = client.put(base + "/reviewers", json={"client_command_id": str(uuid4()), "user_ids": []})
    assert result.status_code == 200, result.text
    roster = client.get(base + "/reviewers")
    assert roster.status_code == 200, roster.text
    assert roster.json()["data"]["items"] == []
    with psycopg.connect(owner_file.read_text().strip()) as c:
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND user_id=%s",
                (ids["org"], ids["peer"]),
            ).fetchone()[0]
            == 2
        )
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND "
                "user_id=%s AND valid_until=valid_from",
                (ids["org"], ids["peer"]),
            ).fetchone()[0]
            == 1
        )
        assert (
            c.execute(
                "SELECT count(*) FROM farm.company_reviewers WHERE organization_id=%s AND "
                "user_id=%s AND valid_until IS NULL",
                (ids["other_org"], ids["peer"]),
            ).fetchone()[0]
            == 1
        )


def test_name_rpc_rechecks_highest_and_never_accepts_foreign_request(rejoin_scene):
    import os
    from pathlib import Path

    import pytest

    from huahai_iot_farm.repository import PostgresFarmRepository

    ids, owner_file, _, _ = rejoin_scene
    foreign_id = str(uuid4())
    with psycopg.connect(owner_file.read_text().strip()) as c:
        c.execute(
            "INSERT INTO farm.company_join_requests(request_id,organization_id,user_id,status) "
            "VALUES(%s,%s,%s,'PENDING')",
            (foreign_id, ids["other_org"], ids["peer"]),
        )
        c.execute(
            "UPDATE farm.company_memberships SET status='ACTIVE' WHERE membership_id=%s",
            (ids["member"],),
        )
    runtime = Path(os.environ["HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE"]).read_text().strip()
    repo = PostgresFarmRepository(lambda: psycopg.connect(runtime))

    def name(actor, request_id):
        return repo.run(
            actor,
            ids["org"],
            lambda tx: tx.one(
                "SELECT farm.current_company_join_request_display_name(%s) AS name", (request_id,)
            )["name"],
        )

    assert name(ids["user"], foreign_id) is None
    with pytest.raises(psycopg.errors.RaiseException, match="HUAI_REASON:SCOPE_FORBIDDEN"):
        name(ids["peer"], ids["request"])
    with psycopg.connect(owner_file.read_text().strip()) as c:
        c.execute(
            "UPDATE iam.company_permission_owners SET state='REVOKED',version=version+1 "
            "WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["boss_iam"]),
        )
    with pytest.raises(psycopg.errors.RaiseException, match="HUAI_REASON:SCOPE_FORBIDDEN"):
        name(ids["user"], ids["request"])


def test_request_list_rechecks_revoked_owner_before_new_transaction(rejoin_scene, monkeypatch):
    ids, owner_file, client, base = rejoin_scene
    service = client.app.state.farm_service
    original = service.context
    revoked = False

    def context(request, *args, **kwargs):
        nonlocal revoked
        actor = original(request, *args, **kwargs)
        if request.url.path.endswith("/join-requests") and not revoked:
            revoked = True
            with psycopg.connect(owner_file.read_text().strip()) as c:
                c.execute(
                    "UPDATE iam.company_permission_owners SET state='REVOKED',version=version+1 "
                    "WHERE organization_id=%s AND user_id=%s",
                    (ids["org"], ids["boss_iam"]),
                )
        return actor

    monkeypatch.setattr(service, "context", context)
    result = client.get(base + "/join-requests")
    assert revoked and result.status_code == 403, result.text
    error = result.json()["error"]
    assert error["reason_code"] == "SCOPE_FORBIDDEN"
    assert any("\u3400" <= char <= "\u9fff" for char in error["message"])
