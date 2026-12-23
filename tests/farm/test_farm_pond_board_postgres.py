"""养殖重做：塘卡片、塘详情、待核销投喂。"""

from test_farm_postgres import (  # noqa: F401  复用专用库夹具
    I,
    ORG_PATH,
    clients,
    command,
    database,
    event,
    post,
    unit,
)

DAY = "2026-10-15"


def board(clients, profile="farmer", **params):
    response = clients[profile].get(ORG_PATH + "/pond-board", params={"day": DAY, **params})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def card(clients, unit_id):
    return next(c for c in board(clients)["items"] if c["unit_id"] == unit_id)


def test_empty_and_opening_balance_estimate(clients):
    u = unit(clients)
    assert card(clients, u)["status"] == "EMPTY" and card(clients, u)["cycle"] is None
    assert card(clients, u)["unit_type"] == "POND"  # 网页靠它认出种植地块，不写“空塘”
    post(
        clients["farmer"],
        "/production/events",
        command(
            event_type="STOCK", occurred_at=DAY + "T08:00:00+08:00", unit_id=u, species_id=I["species_id"],
            count="2000", opening_balance=True, measurement_basis="ESTIMATED", fish_per_jin="4",
        ),
    )
    c = card(clients, u)
    assert c["status"] == "STOCKED" and c["cycle"]["opening_balance"] is True and c["cycle"]["days"] == 1
    # 2000 尾、每斤 4 尾 → 500 斤 = 250 公斤，均标为估算
    assert c["cycle"]["stock"] == {"count": "2000", "weight_kg": "250.0", "basis": "ESTIMATED"}
    assert c["cycle"]["species"]


def test_exact_stock_after_mortality_and_today_facts(clients):
    u = unit(clients)
    s = post(
        clients["farmer"],
        "/production/events",
        command(event_type="STOCK", occurred_at=DAY + "T08:00:00+08:00", unit_id=u, species_id=I["species_id"], count="100"),
    )
    event(clients, "MORTALITY", s["cycle_id"], when=DAY + "T10:00:00+08:00", count="3")
    post(
        clients["farmer"],
        "/production/events",
        command(event_type="FEED", cycle_id=s["cycle_id"], occurred_at=DAY + "T11:00:00+08:00",
                feed_items=[{"feed_name": "膨化料", "quantity_kg": "7.5"}]),
    )
    c = card(clients, u)
    assert c["cycle"]["stock"]["count"] == "97" and c["cycle"]["stock"]["basis"] == "EXACT"
    assert c["today"]["feed_kg"] == "7.500" and c["today"]["mortality_count"] == "3"
    assert c["cycle"]["unreconciled_feeds"] == 1

    detail = clients["farmer"].get(ORG_PATH + f"/pond-board/units/{u}").json()["data"]
    assert detail["totals"]["stocked_count"] == "100.000" and detail["totals"]["mortality_count"] == "3.000"
    assert detail["totals"]["feed_kg"] == "7.500"
    kinds = [t["record_kind"] for t in detail["timeline"]]
    assert kinds[:3] == ["FEED", "MORTALITY", "STOCK"]
    assert detail["timeline"][0]["unreconciled"] is True

    pending = clients["farmer"].get(ORG_PATH + "/pond-board/unreconciled-feeds").json()["data"]["items"]
    assert any(p["unit_id"] == u and p["feed_name"] == "膨化料" for p in pending)


def test_board_respects_scope_and_permissions(clients):
    other = clients["farmer"].get(
        "/api/iot/farm/v1/organizations/" + I["other_organization_id"] + "/pond-board"
    )
    assert other.status_code == 403


def review_days(clients, **params):
    response = clients["reviewer"].get(ORG_PATH + "/pond-board/review-days", params={"until": DAY, "days": 7, **params})
    assert response.status_code == 200, response.text
    return response.json()["data"]["items"]


def group_for(clients, u):
    return next(g for g in review_days(clients) if g["unit_id"] == u and g["date"] == DAY)


def test_confirm_day_only_confirms_seen_revisions_and_flags_mortality(clients):
    u = unit(clients)
    s = post(
        clients["farmer"], "/production/events",
        command(event_type="STOCK", occurred_at=DAY + "T08:00:00+08:00", unit_id=u, species_id=I["species_id"], count="100"),
    )
    event(clients, "MORTALITY", s["cycle_id"], when=DAY + "T10:00:00+08:00", count="5")
    group = group_for(clients, u)
    kinds = {r["record_kind"]: r for r in group["records"]}
    assert set(kinds) == {"STOCK", "MORTALITY"}
    # 测试数据补录在过去日期，因此两条都带“补录晚”；死鱼 5/100 另标“死鱼异常”
    assert {f["code"] for f in kinds["MORTALITY"]["flags"]} == {"LATE_ENTRY", "MORTALITY_SPIKE"}
    assert {f["code"] for f in kinds["STOCK"]["flags"]} == {"LATE_ENTRY"}
    assert kinds["MORTALITY"]["count"] == "5.000"

    # 只确认看到的放苗那条；死鱼那条留给人工看
    seen = [kinds["STOCK"]["revision_id"]]
    result = post(
        clients["reviewer"], f"/pond-board/units/{u}/days/{DAY}/confirm", command(revision_ids=seen), 200
    )
    assert result["confirmed"] == 1 and result["skipped_revision_ids"] == []
    left = group_for(clients, u)
    assert [r["record_kind"] for r in left["records"]] == ["MORTALITY"]


def test_confirm_day_skips_revision_changed_after_viewing(clients):
    u = unit(clients)
    s = post(
        clients["farmer"], "/production/events",
        command(event_type="STOCK", occurred_at=DAY + "T08:00:00+08:00", unit_id=u, species_id=I["species_id"], count="100"),
    )
    seen = group_for(clients, u)["records"][0]
    payload = clients["farmer"].get(ORG_PATH + f"/records/{s['record_id']}").json()["data"]["payload"]
    payload["count"] = "120"
    post(clients["farmer"], f"/records/{s['record_id']}/corrections",
         command(expected_version=1, reason="录错", production=payload), 200)
    result = post(
        clients["reviewer"], f"/pond-board/units/{u}/days/{DAY}/confirm",
        command(revision_ids=[seen["revision_id"]]), 200,
    )
    assert result["confirmed"] == 0 and result["skipped_revision_ids"] == [seen["revision_id"]]


def test_farmer_cannot_confirm(clients):
    u = unit(clients)
    response = clients["farmer"].post(
        ORG_PATH + f"/pond-board/units/{u}/days/{DAY}/confirm", json=command(revision_ids=[str(I["unit_a_id"])])
    )
    assert response.status_code == 403, response.text


def test_timeline_pending_flag_clears_after_confirm(clients):
    u = unit(clients)
    post(
        clients["farmer"], "/production/events",
        command(event_type="STOCK", occurred_at=DAY + "T08:00:00+08:00", unit_id=u, species_id=I["species_id"], count="10"),
    )
    timeline = clients["farmer"].get(ORG_PATH + f"/pond-board/units/{u}").json()["data"]["timeline"]
    assert timeline[0]["review_required"] is True
    seen = [r["revision_id"] for r in group_for(clients, u)["records"]]
    post(clients["reviewer"], f"/pond-board/units/{u}/days/{DAY}/confirm", command(revision_ids=seen), 200)
    timeline = clients["farmer"].get(ORG_PATH + f"/pond-board/units/{u}").json()["data"]["timeline"]
    assert timeline[0]["review_required"] is False


def test_review_days_hidden_from_non_reviewers(clients):
    response = clients["farmer"].get(ORG_PATH + "/pond-board/review-days", params={"until": DAY})
    assert response.status_code == 403


def png():
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(out, format="PNG")
    return out.getvalue()


def test_photo_taken_from_pond_card_goes_to_that_pond_and_cycle(clients):
    from test_farm_postgres import upload

    u = unit(clients)
    s = post(
        clients["farmer"], "/production/events",
        command(event_type="STOCK", occurred_at=DAY + "T08:00:00+08:00", unit_id=u, species_id=I["species_id"], count="10"),
    )
    asset = upload(clients["farmer"], png())
    photo = post(
        clients["farmer"], "/photos",
        command(asset_id=asset, capture_kind="CAMERA", capture_at=DAY + "T09:00:00+08:00", time_source="DEVICE", unit_id=u),
    )
    assert photo["assignment_state"] == "UNIT_CYCLE"
    detail = clients["farmer"].get(ORG_PATH + f"/photos/{photo['photo_id']}").json()["data"]
    assert detail["unit_id"] == u and detail["cycle_id"] == s["cycle_id"] and detail["method"] == "MANUAL"


def test_photo_with_pond_but_unknown_time_is_pond_only_and_without_pond_stays_automatic(clients):
    from test_farm_postgres import upload

    u = unit(clients)
    pond_only = post(
        clients["farmer"], "/photos",
        command(asset_id=upload(clients["farmer"], png()), capture_kind="ALBUM", unit_id=u),
    )
    assert pond_only["assignment_state"] == "UNIT_ONLY"
    automatic = post(
        clients["farmer"], "/photos",
        command(asset_id=upload(clients["farmer"], png()), capture_kind="ALBUM"),
    )
    assert automatic["assignment_state"] == "UNASSIGNED"
