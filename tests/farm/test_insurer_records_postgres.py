"""保险查看：养殖记录 GET /insurer/units/{unit_id}/records（第 2 期 Task 5）。
生产记录用养殖公司超管（ins.farm）走现有 /production/events 接口造。
前提：本地专用测试库（已执行 070–074）。场景用 insurer_scene 的 ins。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from insurer_scene import grant, ins, platform, scene  # noqa: F401
from people_scene import PREFIX, command, data, error


def _species(ins):  # noqa: F811
    species = str(uuid4())
    with platform() as c:
        c.execute(
            "INSERT INTO farm.species(species_id,organization_id,category,name,code,quantity_unit) "
            "VALUES(%s,%s,'AQUACULTURE','南美白对虾',%s,'尾')",
            (species, ins.org, "INS-SHRIMP-" + species[:8]),
        )
        c.execute(
            "INSERT INTO farm.site_settings(organization_id,station_id,business_timezone) "
            "VALUES(%s,%s,'Asia/Shanghai') ON CONFLICT DO NOTHING",
            (ins.org, ins.station),
        )
    return species


def _at(hours_ago):
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()


def _event(ins, hours_ago, **body):  # noqa: F811
    return data(
        ins.farm.post(ins.s.path("/production/events"), json=command(occurred_at=_at(hours_ago), **body)), 201
    )


def _stock(ins, count="300000"):  # noqa: F811
    return _event(ins, 30, event_type="STOCK", unit_id=ins.pond_a, species_id=_species(ins), count=count)


def _records(ins, unit=None, **params):  # noqa: F811
    return ins.client.get(f"{PREFIX}/insurer/units/{unit or ins.pond_a}/records", params=params)


def test_records_timeline_for_one_pond(ins):  # noqa: F811
    stock = _stock(ins)
    _event(ins, 20, event_type="FEED", cycle_id=stock["cycle_id"],
           feed_items=[{"feed_name": "膨化料", "quantity_kg": "42"}])
    _event(ins, 10, event_type="MORTALITY", cycle_id=stock["cycle_id"], count="120")
    grant(ins, [ins.pond_a], ["PROFILE", "RECORDS"])

    response = _records(ins)
    body = data(response)
    assert body["available"] is True
    events = body["events"]["items"]
    assert [e["event_type"] for e in events] == ["MORTALITY", "FEED", "STOCK"]
    mortality, feed, stocked = events
    assert (stocked["direction"], stocked["count"], stocked["feed_kg"]) == ("IN", "300000.000", None)
    assert (mortality["direction"], mortality["count"]) == ("OUT", "120.000")
    assert feed["direction"] is None and feed["feed_kg"] == "42.000" and feed["count"] is None
    assert {e["recorder_name"] for e in events} == {"超管"}
    assert all(e["other_units"] == [] for e in events)
    assert set(stocked) == {"record_id", "event_type", "occurred_at", "business_date", "recorder_name",
                            "direction", "count", "weight_kg", "feed_kg", "other_units"}

    assert len(body["cycles"]) == 1
    assert body["cycles"][0]["species"] == ["南美白对虾"]
    assert body["cycles"][0]["cycle_id"] == stock["cycle_id"]
    assert set(body["cycles"][0]) == {"cycle_id", "state", "opened_at", "closed_at", "species"}
    assert {(d["event_type"], d["business_date"]) for d in body["daily"]} == {
        (e["event_type"], e["business_date"]) for e in events
    }
    assert next(d for d in body["daily"] if d["event_type"] == "FEED")["feed_kg"] == "42.000"
    assert all(set(d) == {"business_date", "event_type", "direction", "count", "weight_kg", "feed_kg"}
               for d in body["daily"])

    with platform() as c:
        phone = c.execute("SELECT phone FROM farm.business_users WHERE display_name='超管' AND user_id IN "
                          "(SELECT user_id FROM farm.company_memberships WHERE organization_id=%s)",
                          (ins.org,)).fetchone()[0]
    for hidden in (phone, "lot_id", "supplier", "warehouse"):
        assert hidden not in response.text


def test_transfer_hides_ungranted_counterpart(ins):  # noqa: F811
    stock = _stock(ins)
    _event(ins, 5, event_type="TRANSFER", source={"cycle_id": stock["cycle_id"], "count": "1000"},
           destinations=[{"unit_id": ins.pond_b, "count": "1000"}])

    def transfer():
        events = data(_records(ins))["events"]["items"]
        return next(e for e in events if e["event_type"] == "TRANSFER")

    grant(ins, [ins.pond_a], ["PROFILE", "RECORDS"])
    moved = transfer()
    assert (moved["direction"], moved["count"], moved["other_units"]) == ("OUT", "1000.000", ["其他塘"])

    grant(ins, [ins.pond_b], ["PROFILE"])  # pond_b 授权了但没开“养殖记录”
    assert transfer()["other_units"] == ["其他塘"]

    grant(ins, [ins.pond_b], ["PROFILE", "RECORDS"])
    assert transfer()["other_units"] == ["东平基地2号塘"]


def test_records_gate_and_pagination(ins):  # noqa: F811
    stock = _stock(ins)
    _event(ins, 10, event_type="MORTALITY", cycle_id=stock["cycle_id"], count="5")
    grant(ins, [ins.pond_a], ["PROFILE"])
    assert error(_records(ins), 404) == "RESOURCE_NOT_FOUND"

    grant(ins, [ins.pond_a], ["RECORDS"])
    first = data(_records(ins, limit=1))["events"]
    assert len(first["items"]) == 1 and first["next_cursor"]
    second = data(_records(ins, limit=1, cursor=first["next_cursor"]))["events"]
    assert len(second["items"]) == 1
    assert second["items"][0]["record_id"] != first["items"][0]["record_id"]
    assert [first["items"][0]["event_type"], second["items"][0]["event_type"]] == ["MORTALITY", "STOCK"]

    # 作废记录：events 少一条；作废首次放苗（已无后续记录）后作废的塘期不出现
    def void(record_id):
        data(ins.farm.post(ins.s.path(f"/records/{record_id}/voids"),
                           json=command(expected_version=1, reason="填错作废")))

    void(first["items"][0]["record_id"])
    body = data(_records(ins))
    assert [e["event_type"] for e in body["events"]["items"]] == ["STOCK"]
    void(stock["record_id"])
    body = data(_records(ins))
    assert body["events"]["items"] == [] and body["cycles"] == []
