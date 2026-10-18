"""Pond-map routes use the same authenticated farm transaction entry point."""

from uuid import UUID

from fastapi import Request

from . import pond_map_service as maps


def install(router, run, service):
    prefix = "/organizations/{organization_id}"

    @router.get(prefix + "/pond-maps/options")
    def options(request: Request, organization_id: UUID):
        return run(request, organization_id, lambda tx: maps.options(tx, service))

    @router.get(prefix + "/pond-maps")
    def listing(request: Request, organization_id: UUID):
        return run(request, organization_id, maps.list_maps)

    @router.post(prefix + "/pond-maps")
    def create(request: Request, organization_id: UUID, body: maps.MapCreate):
        return run(request, organization_id, lambda tx: maps.create_map(tx, body), True, 201)

    @router.get(prefix + "/pond-maps/{map_id}")
    def detail(request: Request, organization_id: UUID, map_id: UUID):
        return run(request, organization_id, lambda tx: maps.detail(tx, map_id))

    @router.post(prefix + "/pond-maps/{map_id}/analysis-jobs")
    def analyze(request: Request, organization_id: UUID, map_id: UUID, body: maps.Analyze):
        return run(request, organization_id, lambda tx: maps.analyze(tx, map_id, body, service), True, 201)

    @router.get(prefix + "/pond-map-jobs/{job_id}")
    def job(request: Request, organization_id: UUID, job_id: UUID):
        return run(request, organization_id, lambda tx: maps.job_detail(tx, job_id))

    @router.post(prefix + "/pond-map-items/{item_id}/resolve")
    def resolve(request: Request, organization_id: UUID, item_id: UUID, body: maps.Resolve):
        return run(request, organization_id, lambda tx: maps.resolve(tx, item_id, body), True)
