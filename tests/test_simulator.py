from huahai_iot.simulator import DEMO_STATION, demo_payloads


def test_demo_payloads_are_current_protocol_numbers() -> None:
    payloads = demo_payloads(timestamp=1_800_000_000)
    assert {payload["code"] for payload in payloads} >= {
        41202,
        41206,
        41207,
        41208,
        42403,
        42404,
    }
    assert all(payload["data"]["node_id"] == DEMO_STATION for payload in payloads)
    assert all(isinstance(payload["data"]["value"], float) for payload in payloads)

