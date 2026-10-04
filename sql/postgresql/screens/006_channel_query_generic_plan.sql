-- The parameter-sensitive custom plan can exceed the existing five-second
-- bound after multi-probe backlog ingestion. A real scoped-login comparison
-- returned the same seven rows in ~0.6s with the generic plan. Keep timeout,
-- authorization, RLS, bindings and output identical; scope this GUC to the RPC.
BEGIN;
SET LOCAL lock_timeout='10s';
ALTER FUNCTION admin_rpc.telemetry_channel_query(uuid,integer,bigint,bigint,boolean,uuid,text)
 SET plan_cache_mode='force_generic_plan';
COMMIT;
