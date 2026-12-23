"""长列表按页码取（请求带 offset）：总数、筛选、排序、翻页不重不漏；看不到的塘不计数、不给内容；旧读法不变。"""

import io
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from PIL import Image
from test_alert_cases_postgres import make_alert
from test_farm_postgres import (  # noqa: F401
    ORG_PATH,
    I,
    clients,
    command,
    database,
    event,
    post,
    scoped_client,
    stock,
    unit,
    upload,
)

from huahai_iot_farm.koi_board import _natural_key
from huahai_iot_farm.local_fixture import LOCAL_PROFILES
from huahai_iot_farm.repository import PostgresFarmRepository

DAY = "2026-10-15"


def read(client, path, expect=200, /, **params):
    response = client.get(ORG_PATH + path, params=params)
    assert response.status_code == expect, response.text
    return response.json().get("data")


def unit_of(clients, stocked):
    return read(clients["farmer"], f"/batches/{stocked['batch_id']}")["cycles"][0]["unit_id"]


def issue(clients, quantity="100", **recipient):
    lot = post(clients["admin"], "/feed-lots",
               command(product_id=I["product_id"], lot_number="LONG-LIST-" + str(uuid4())))["lot_id"]
    document = post(clients["farmer"], "/inventory/documents", command(
        document_type="ISSUE", occurred_at=DAY + "T08:00:00+08:00",
        lines=[{"lot_id": lot, "quantity_kg": quantity, "from_warehouse_id": I["base_warehouse_id"],
                **(recipient or {"recipient_group_id": I["group_id"]})}]))
    return lot, document


def test_events_pages_filters_and_amounts(clients):
    farmer = clients["farmer"]
    stocked, _ = stock(clients)
    pond = unit_of(clients, stocked)
    for hour, count in (("10", "1"), ("11", "2"), ("12", "3")):
        event(clients, "MORTALITY", stocked["cycle_id"], f"{DAY}T{hour}:00:00+08:00", count=count,
              note="翻塘 5% 损耗" if hour == "11" else None)

    pages = [read(farmer, "/production/events", unit_id=pond, limit=2, offset=o) for o in (0, 2)]
    assert [p["total"] for p in pages] == [4, 4]
    assert [p["has_more"] for p in pages] == [True, False]
    rows = [row for page in pages for row in page["items"]]
    assert [row["count"] for row in rows] == ["3.000", "2.000", "1.000", "100.000"]
    oldest = read(farmer, "/production/events", unit_id=pond, limit=1, offset=0, sort="occurred_at")
    assert oldest["items"][0]["record_id"] == rows[-1]["record_id"]

    dead = read(farmer, "/production/events", unit_id=pond, offset=0, event_type="MORTALITY", date_from=DAY, date_to=DAY)
    assert dead["total"] == 3
    # 搜索里的 % 按原字找，不当通配符
    assert read(farmer, "/production/events", unit_id=pond, offset=0, q="5%")["total"] == 1
    assert read(farmer, "/production/events", unit_id=pond, offset=0, q="9%")["total"] == 0

    # 旧读法：没有总数，也不多带字段
    old = read(farmer, "/production/events", unit_id=pond, limit=2)
    assert old["next_cursor"] and "total" not in old and "count" not in old["items"][0]
    for bad in ({"offset": 0, "sort": "note"}, {"offset": -1}, {"offset": 0, "cursor": old["next_cursor"]},
                {"offset": 0, "date_from": "2026-10-16", "date_to": DAY}):
        read(farmer, "/production/events", 422, **bad)


def test_scoped_member_counts_only_own_ponds(database, tmp_path, clients):
    mine, other = (stock(clients)[0] for _ in range(2))
    my_pond, other_pond = unit_of(clients, mine), unit_of(clients, other)
    post(clients["farmer"], "/production/events", command(
        event_type="TRANSFER", occurred_at=DAY + "T09:00:00+08:00", note="隔壁塘的底价88",
        source={"cycle_id": other["cycle_id"], "count": "40"},
        destinations=[{"unit_id": my_pond, "cycle_id": mine["cycle_id"], "count": "40"}]))
    member, _ = scoped_client(database, tmp_path, my_pond)

    events = read(member, "/production/events", offset=0)
    kinds = {row["event_type"]: row for row in events["items"]}
    assert events["total"] == len(events["items"]) == 2 and kinds["STOCK"]["count"] == "100.000"
    # 从看不到的塘转来的：列得出来，但不给塘名、数量和备注，也不能拿备注里的字去试
    assert [kinds["TRANSFER"][key] for key in ("unit_name", "count", "note")] == [None] * 3
    assert read(member, "/production/events", offset=0, q="底价88")["total"] == 0
    assert read(clients["farmer"], "/production/events", offset=0, unit_id=my_pond, q="底价88")["total"] == 1
    path = f"/pond-board/units/{my_pond}"
    assert [(row["count"], row["note"]) for row in read(member, path, offset=0)["items"]] == [
        (None, None), ("100.000", None)]
    assert read(clients["farmer"], path, offset=0)["items"][0]["note"] == "隔壁塘的底价88"
    for path in ("/production/events", "/batches"):
        assert read(member, path, offset=0, unit_id=other_pond)["total"] == 0
    read(member, f"/pond-board/units/{other_pond}", 404, offset=0)
    make_alert(other_pond)
    assert read(member, "/alerts", offset=0)["total"] == 0


def test_feed_destinations_filter_by_what_is_left(clients):
    farmer = clients["farmer"]
    lot, document = issue(clients)
    listed = read(farmer, "/inventory/documents", offset=0, lot_id=lot)["items"]
    assert [(row["quantity_kg"], row["warehouse_name"] is not None) for row in listed] == [("100.000", True)]

    def destinations(**params):
        return read(farmer, "/material-destination-summary", offset=0, lot_id=lot, **params)

    whole = destinations(unused="yes")
    assert whole["total"] == 1 and whole["withheld"] == 0
    assert whole["items"][0]["unused_kg"] == "100.000" and whole["items"][0]["occurred_at"]
    post(farmer, "/inventory/documents", command(
        document_type="RETURN", occurred_at=DAY + "T10:00:00+08:00",
        lines=[{"lot_id": lot, "quantity_kg": "100", "to_warehouse_id": I["base_warehouse_id"],
                "return_issue_line_id": document["line_ids"][0],
                "return_issue_revision_id": document["revision_id"]}]))
    assert destinations(unused="yes")["total"] == 0
    assert destinations()["items"][0]["unused_kg"] == "0.000"


def test_partly_hidden_destination_is_not_revealed_by_filters(database, tmp_path, clients):
    """领给隔壁塘、用过再改到我的塘：去向说不全，只报有一条看不全，不能靠“还有剩的”筛出来。"""
    farmer = clients["farmer"]
    mine, other = (stock(clients)[0] for _ in range(2))
    my_pond, other_pond = unit_of(clients, mine), unit_of(clients, other)
    lot, document = issue(clients, recipient_unit_id=other_pond)
    event(clients, "FEED", other["cycle_id"], feeds=[{
        "issue_line_id": document["line_ids"][0], "source_binding_revision_id": document["revision_id"],
        "lot_id": lot, "quantity_kg": "20"}])
    payload = read(farmer, f"/records/{document['record_id']}")["payload"]
    payload["lines"][0]["recipient_unit_id"] = my_pond
    post(farmer, f"/records/{document['record_id']}/corrections", command(
        expected_version=1, reason="领错塘", inventory={**payload, "client_command_id": str(uuid4())}), 200)
    member, _ = scoped_client(database, tmp_path, my_pond)

    def counts(client, **asked):
        found = read(client, "/material-destination-summary", offset=0, lot_id=lot, **asked)
        return found["total"], found["withheld"], len(found["items"])

    assert [counts(member, **asked) for asked in ({}, {"unused": "yes"}, {"unused": "over"})] == [
        (1, 1, 0), (0, 0, 0), (0, 0, 0)]
    assert counts(farmer, unused="yes") == (1, 0, 1)


def test_review_queue_knows_the_pond_of_every_record(clients):
    """领料、分料、照片也写着是哪口塘，按塘筛、按塘名搜都找得到；撤销的按撤销前的塘算。"""
    farmer, reviewer = clients["farmer"], clients["reviewer"]
    stocked, _ = stock(clients)
    pond = unit_of(clients, stocked)
    _, document = issue(clients)
    post(farmer, "/material-allocations", command(
        issue_line_id=document["line_ids"][0], source_binding_revision_id=document["revision_id"],
        occurred_at=datetime.now(UTC).isoformat(), allocations=[{"unit_id": pond, "quantity_kg": "60"}]))
    issue(clients, recipient_unit_id=pond)
    image = io.BytesIO()
    Image.new("RGB", (10, 10), "teal").save(image, format="PNG")
    photo = post(farmer, "/photos", command(
        asset_id=upload(farmer, image.getvalue()), capture_kind="CAMERA", unit_id=pond))["photo_id"]
    post(farmer, f"/photos/{photo}/corrections", command(expected_version=1, reason="补充说明", note="新版"), 200)
    dead = event(clients, "MORTALITY", stocked["cycle_id"], DAY + "T10:00:00+08:00", count="1")
    post(farmer, f"/records/{dead['record_id']}/voids", command(expected_version=1, reason="填错了"), 200)

    def queue(**params):
        return read(reviewer, "/review-queue", offset=0, limit=50, **params)

    rows = queue(unit_id=pond)["items"]
    kinds = {row["record_kind"]: row["effect_status"] for row in rows}
    assert {"ISSUE", "ALLOCATION", "PHOTO", "MORTALITY"} <= set(kinds) and kinds["MORTALITY"] == "VOIDED"
    [name] = {row["unit_name"] for row in rows}
    assert name and {row["record_id"] for row in rows} <= {row["record_id"] for row in queue(q=name)["items"]}


def test_alerts_sort_and_dates(clients):
    from datetime import timedelta

    pond = unit(clients)
    old_critical = make_alert(pond, metric=41201, severity="CRITICAL", opened_ago=timedelta(days=3))
    new_warning = make_alert(pond, metric=41206, opened_ago=timedelta(minutes=5))

    def ids(**params):
        found = read(clients["farmer"], "/alerts", unit_id=pond, offset=0, **params)
        assert found["counts"]["active"] == 2
        return [row["alert_id"] for row in found["items"]], found["total"]

    assert ids() == ([old_critical, new_warning], 2)
    assert ids(sort="-opened_at") == ([new_warning, old_critical], 2)
    assert ids(severity="WARNING") == ([new_warning], 1)
    assert ids(sort="-opened_at", limit=1) == ([new_warning], 2)
    read(clients["farmer"], "/alerts", 422, sort="opened_at")


def test_names_sort_by_the_number_inside(clients):
    mark, day = uuid4().hex[:6], "2026-10-16"
    for number in ("10", "2", "1"):
        pond = post(clients["admin"], "/units", command(
            group_id=I["group_id"], unit_type="POND", name=f"{mark}塘{number}号"))["unit_id"]
        stock(clients, pond, when=day + "T08:00:00+08:00")
    names = [row["unit_name"] for row in read(
        clients["farmer"], "/production/events", offset=0, sort="unit_name", q=mark)["items"]]
    assert names == [f"{mark}塘{number}号" for number in ("1", "2", "10")]


def test_pond_records_page_without_board(clients):
    stocked, _ = stock(clients)
    pond = unit_of(clients, stocked)
    for hour in ("10", "11"):
        event(clients, "MORTALITY", stocked["cycle_id"], f"{DAY}T{hour}:00:00+08:00", count="1")
    path = f"/pond-board/units/{pond}"
    first = read(clients["farmer"], path, offset=0, limit=2)
    assert first["total"] == 3 and first["has_more"] and "cycle" not in first
    assert [r["record_id"] for r in read(clients["farmer"], path, limit=60)["timeline"]] == [
        r["record_id"] for r in first["items"] + read(clients["farmer"], path, offset=2, limit=2)["items"]]
    assert read(clients["farmer"], path, offset=0, todo="reconcile")["total"] == 0


# 每条列表的每种排序和筛选都真跑一遍 SQL
EVERY = {
    "/production/events": (["occurred_at", "-unit_name", "event_type"],
                           {"review_status": "PENDING", "station_id": I["station_id"], "q": "塘"}),
    "/batches": (["-start_date", "end_date", "batch_code"],
                 {"status": "ACTIVE", "species_id": I["species_id"], "station_id": I["station_id"], "q": "a"}),
    "/review-queue": (["received_at", "-occurred_at"], {"record_kind": "PRODUCTION", "unit_id": I["unit_a_id"], "q": "塘"}),
    "/discrepancies": (["created_at", "-difference"], {"status": "OPEN", "reason_code": "WAREHOUSE_BALANCE_NEGATIVE"}),
    "/inventory/documents": (["occurred_at", "document_type"],
                             {"document_type": "ISSUE", "warehouse_id": I["base_warehouse_id"]}),
    "/material-issues": (["occurred_at", "-quantity_kg"], {"unit_id": I["unit_a_id"]}),
    "/material-allocations": (["occurred_at", "-quantity_kg"], {"unit_id": I["unit_a_id"], "group_id": I["group_id"]}),
    "/material-destination-summary": (["occurred_at", "-unused_kg", "issued_kg"],
                                      {"group_id": I["group_id"], "unused": "over"}),
    "/photos": (["created_at", "-capture_at"], {"station_id": I["station_id"], "q": "塘"}),
    "/document-jobs": (["created_at"], {"state": "FAILED"}),
    "/counting-jobs": (["-created_at"], {"state": "FAILED"}),
    "/alerts": (["severity", "opened_at", "-ended_at"], {"station_id": I["station_id"], "kind": "WATER"}),
    "/quality-reports": (["-created_at", "date_to", "title"], {"q": "报告"}),
    "/lab-documents": (["valid_until", "title"], {"q": "证", "expiry": "soon"}),
}


@pytest.mark.parametrize("path", EVERY)
def test_every_sort_and_filter_runs(clients, path):
    sorts, filters = EVERY[path]
    client = clients["reviewer" if path == "/review-queue" else "admin"]
    for sort in sorts:
        page = read(client, path, offset=0, limit=10, sort=sort)
        assert page["total"] >= len(page["items"]) and page["next_cursor"] is None
    days = {} if path in {"/document-jobs", "/counting-jobs", "/quality-reports", "/lab-documents"} else {
        "date_from": "2026-01-01", "date_to": "2030-01-01"}
    assert read(client, path, offset=0, **filters, **days)["total"] >= 0


def test_small_lists_that_only_add_a_total(clients):
    admin = clients["admin"]
    assert read(admin, "/device-work-orders", offset=0, limit=10)["total"] >= 0
    assert "total" not in read(admin, "/device-work-orders")
    assert read(admin, "/pond-board/unreconciled-feeds")["has_more"] is False
    overview = read(admin, "/overview", scope="COMPANY", offset=0, limit=2)["units"]
    assert len(overview["items"]) == 2 and overview["total"] > 2 and overview["next_cursor"] is None
    assert "total" not in read(admin, "/overview", scope="COMPANY", limit=2)["units"]
    whole = read(admin, "/overview", scope="COMPANY", offset=0, limit=200)
    name = whole["units"]["items"][0]["name"]
    found = read(admin, "/overview", scope="COMPANY", offset=0, limit=200, q=name)
    assert [u for u in whole["units"]["items"] if name in u["name"]] == found["units"]["items"]
    assert found["modules"] == whole["modules"], "搜塘名只收窄名单，上面的合计不变"
    by_name = [u["name"] for u in read(admin, "/overview", scope="COMPANY", offset=0, limit=200, sort="name")["units"]["items"]]
    assert len(by_name) > 2 and by_name == sorted(by_name, key=_natural_key)


def test_report_standards_search(database):
    from huahai_iot_farm import quality_reports

    class Reader:
        """只补上读标准要的那一项权限，其余全走真的事务。"""

        def __init__(self, tx, filters):
            tx.pagination = (b"key", None, 10, filters)
            self.tx = tx

        def __getattr__(self, name):
            return getattr(self.tx, name)

        def permissions(self):
            return {quality_reports.STANDARD_READ}

    def standards(**filters):
        return PostgresFarmRepository(database).run(
            UUID(LOCAL_PROFILES["admin"]), UUID(I["organization_id"]),
            lambda tx: quality_reports.list_standards(Reader(tx, {"offset": "0", **filters}), filters))

    for sort in ("number", "title", "-updated_at"):
        assert standards(sort=sort, category="WATER")["total"] >= 0
    assert standards(q="不会有这个标准号")["total"] == 0
