"""AI 拍照识别的 6 条公司接口（约定 §3）。权限都在 kb_recognition_service 里、本次请求的事务内判断。"""

from uuid import UUID

from fastapi import Request

from . import kb_recognition_service as kbr

ORG_PATH = "/organizations/{organization_id}"


def install(router, service, result) -> None:
    def call(request, organization_id, operation, write=False):
        actor = service.context(request, organization_id, write)
        return service.run(actor, organization_id, operation)

    @router.get(ORG_PATH + "/kb-recognition/config")
    def kb_recognition_config(request: Request, organization_id: UUID):
        data = call(request, organization_id, lambda tx: kbr.config(tx, service))
        return result(request, data)

    @router.post(ORG_PATH + "/kb-recognition-jobs")
    def kb_recognition_create(request: Request, organization_id: UUID, body: kbr.JobCreate):
        job, replayed = call(request, organization_id, lambda tx: kbr.create_job(tx, body, service), True)
        return result(request, job, 200 if replayed else 201)

    @router.get(ORG_PATH + "/kb-recognition-jobs")
    def kb_recognition_list(request: Request, organization_id: UUID):
        params = dict(request.query_params)
        data = call(request, organization_id, lambda tx: kbr.list_jobs(tx, params, service))
        return result(request, data)

    @router.get(ORG_PATH + "/kb-recognition-jobs/{job_id}")
    def kb_recognition_detail(request: Request, organization_id: UUID, job_id: UUID):
        data = call(request, organization_id, lambda tx: kbr.get_job(tx, job_id, service))
        return result(request, data)

    @router.post(ORG_PATH + "/kb-recognition-jobs/{job_id}/retry")
    def kb_recognition_retry(request: Request, organization_id: UUID, job_id: UUID, body: kbr.JobRetry):
        job, replayed = call(
            request, organization_id, lambda tx: kbr.retry_job(tx, job_id, body, service), True
        )
        return result(request, job, 200 if replayed else 201)

    @router.post(ORG_PATH + "/kb-recognition-jobs/{job_id}/reviews")
    def kb_recognition_review(request: Request, organization_id: UUID, job_id: UUID, body: kbr.ReviewCreate):
        data = call(request, organization_id, lambda tx: kbr.add_review(tx, job_id, body, service), True)
        return result(request, data)
