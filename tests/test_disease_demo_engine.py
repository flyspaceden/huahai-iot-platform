from huahai_iot_admin.disease_demo_engine import DemoRun, restore_demo_run


def test_restoring_test_run_replays_identical_state_and_preserves_operator_notes():
    run = DemoRun("water_parasite", seed=42, run_id="0123456789abcdef0123456789abcdef")
    run.advance(2)
    event = next(item for item in run.events if item["status"] == "OPEN")
    task = next(item for item in run.tasks if item["event_id"] == event["id"])
    run.acknowledge(event["id"], "演示巡检已记录")
    run.complete_task(task["id"], "演示复测完成")

    stored = run.payload()
    restored = restore_demo_run(stored)
    assert restored.payload() == stored


def test_restore_rejects_payload_without_test_only_provenance():
    run = DemoRun("plant_baseline", seed=1)
    payload = run.payload()
    payload["data_truth"] = "FIELD_VERIFIED"
    try:
        restore_demo_run(payload)
    except ValueError as error:
        assert "invalid demo snapshot" in str(error)
    else:
        raise AssertionError("non-test state must not enter the disease demo replay")
