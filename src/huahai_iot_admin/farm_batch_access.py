"""Keep legacy batch reads inside the farm member's current pond scope."""

from collections import defaultdict


def visible_farm_batches(service, request, batches, stations):
    if service is None:
        return set()
    companies = defaultdict(list)
    for batch in batches:
        if batch.farm_managed:
            # The IAM catalogue establishes the batch's company before farm reads.
            station = stations.get(batch.station_id)
            if station:
                companies[str(station.organization_id)].append(str(batch.batch_id))
    visible = set()
    for company, identifiers in companies.items():
        try:
            actor = service.context(request, company)

            def read(tx, company=company, identifiers=identifiers):
                tx.require("production.read")
                scope, params = tx.scope_sql("unit", "u")
                return tx.all(
                    "SELECT DISTINCT l.batch_id FROM farm.cycle_batch_links l "
                    "JOIN farm.unit_cycles c USING(cycle_id) JOIN farm.production_units u USING(unit_id) "
                    f"WHERE l.organization_id=%s AND l.batch_id=ANY(%s::uuid[]) AND ({scope})",
                    [company, identifiers, *params],
                )

            visible.update(str(row["batch_id"]) for row in service.run(actor, company, read))
        except Exception as error:
            if getattr(error, "status", getattr(error, "status_code", None)) not in {401, 403, 404}:
                raise
    return visible
