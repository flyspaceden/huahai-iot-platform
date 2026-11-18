"""只用显式的隔离库，验证资料任务中断后的操作回执。"""

from uuid import uuid4

from test_pond_maps_postgres import data, isolated_scene, maps_scene  # noqa: F401


def test_list_resumes_queued_document_and_closes_expired_task(maps_scene):
    scene = maps_scene
    asset, _ = scene.upload(purpose="DOCUMENT")
    queued, interrupted, active = [uuid4() for _ in range(3)]
    with scene.owner() as connection:
        for job, state, started in (
            (queued, "QUEUED", None),
            (interrupted, "RUNNING", "2000-01-01T00:00:00Z"),
            (active, "RUNNING", "now"),
        ):
            connection.execute(
                """INSERT INTO farm.document_jobs
                (job_id,organization_id,created_by,client_job_id,name,state,started_at)
                VALUES(%s,%s,%s,%s,'本地资料整理',%s,%s::timestamptz)""",
                (job, scene.ids["org"], scene.ids["user"], uuid4(), state, started),
            )
            connection.execute(
                """INSERT INTO farm.document_job_items(job_id,organization_id,asset_id,position)
                VALUES(%s,%s,%s,0)""",
                (job, scene.ids["org"], asset),
            )
    path = scene.base + "/document-jobs"
    assert scene.peer.get(f"{path}/{queued}").status_code in {403, 404}
    with scene.owner() as connection:
        assert connection.execute("SELECT state FROM farm.document_jobs WHERE job_id=%s", (queued,)).fetchone() == ("QUEUED",)
    results = {row["job_id"]: row for row in data(scene.admin.get(path))["items"]}
    assert results[str(interrupted)]["state"] == "FAILED"
    assert results[str(interrupted)]["error_code"] == "JOB_INTERRUPTED"
    assert results[str(active)]["state"] == "RUNNING"
    completed = data(scene.admin.get(f"{path}/{queued}"))
    assert completed["state"] == "SUCCEEDED" and completed["result_asset_id"]
    assert data(scene.admin.get(f"{path}/{queued}"))["result_asset_id"] == completed["result_asset_id"]
