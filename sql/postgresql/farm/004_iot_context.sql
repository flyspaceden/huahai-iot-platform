BEGIN;
GRANT SELECT ON farm.cycle_batch_links TO huahai_farm_iot_read_owner;
CREATE FUNCTION farm.iot_station_alerts(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 IF NOT EXISTS(SELECT 1 FROM iot.stations st JOIN iot.organizations o USING(organization_id)
 JOIN farm.company_memberships m ON m.organization_id=st.organization_id AND m.user_id=farm.actor()
 WHERE st.station_id=target AND st.organization_id=farm.company() AND st.status='ACTIVE'
  AND o.status='ACTIVE' AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY' OR EXISTS(
   SELECT 1 FROM farm.member_scopes s WHERE s.membership_id=m.membership_id AND s.station_id=target
   AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now()))))
 THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(row_to_json(x)),'[]'::jsonb) INTO result FROM (
  SELECT a.alert_id,a.station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
    'STATION'::text AS actual_scope FROM iot.alerts a WHERE a.station_id=target
   ORDER BY a.triggered_at DESC,a.alert_id LIMIT 201
 ) x;
 RETURN result;
END $$;
ALTER FUNCTION farm.iot_station_alerts(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_station_alerts(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_station_alerts(uuid) TO huahai_farm_runtime;
CREATE FUNCTION farm.iot_unit_advice(target uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;
BEGIN
 IF NOT farm.can_read_unit(target) THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 SELECT coalesce(jsonb_agg(row_to_json(x)),'[]'::jsonb) INTO result FROM (
  SELECT a.advice_id,a.station_id,a.batch_id,a.advice_type,a.severity,a.title,a.content,a.confidence,
   a.rule_version,a.model_name,a.model_version,a.review_status,a.valid_from,a.valid_until,a.generated_at,
   'BATCH_CONTEXT'::text AS association_basis
  FROM iot.decision_advice a JOIN farm.production_units u ON u.station_id=a.station_id AND u.unit_id=target
  WHERE a.review_status='APPROVED' AND a.valid_from<=now() AND (a.valid_until IS NULL OR a.valid_until>now())
   AND EXISTS(SELECT 1 FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
    WHERE l.batch_id=a.batch_id AND c.unit_id=target AND l.valid_until IS NULL)
  ORDER BY a.generated_at DESC,a.advice_id LIMIT 201
 ) x;
 RETURN result;
END $$;
GRANT SELECT ON farm.unit_cycles TO huahai_farm_iot_read_owner;
ALTER FUNCTION farm.iot_unit_advice(uuid) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_unit_advice(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_unit_advice(uuid) TO huahai_farm_runtime;
COMMIT;
