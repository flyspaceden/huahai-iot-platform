-- 保留旧RPC；新历史读取在真实来源中执行keyset和limit，不截断后假称有下一页。
BEGIN;
CREATE INDEX IF NOT EXISTS farm_alert_history_idx ON iot.alerts(station_id,triggered_at DESC,alert_id DESC);
CREATE INDEX IF NOT EXISTS farm_advice_history_idx ON iot.decision_advice(station_id,generated_at DESC,advice_id DESC);
CREATE OR REPLACE FUNCTION farm.iot_history_page(selected_kind text,selected_unit uuid,selected_station uuid,
 selected_status text,since_at timestamptz,until_at timestamptz,
 after_at timestamptz,after_id text,page_size integer)
RETURNS TABLE(item jsonb,history_at timestamptz,history_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF selected_kind IS NULL OR selected_station IS NULL OR selected_kind NOT IN ('alerts','station_alerts','advice') OR page_size NOT BETWEEN 1 AND 200
 OR page_size IS NULL OR (after_at IS NULL)<>(after_id IS NULL)
 OR length(after_id)>96 OR (since_at IS NOT NULL AND until_at IS NOT NULL AND since_at>until_at)
 OR (selected_status IS NOT NULL AND selected_status NOT IN ('OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED'))
 OR (selected_kind='advice' AND selected_status IS NOT NULL) THEN
  RAISE EXCEPTION 'HUAI_REASON:VALIDATION_FAILED';
 END IF;
 IF selected_kind='station_alerts' THEN
  IF selected_unit IS NOT NULL OR NOT EXISTS(
   SELECT 1 FROM iot.stations st JOIN iot.organizations o USING(organization_id)
   JOIN farm.company_memberships m ON m.organization_id=st.organization_id AND m.user_id=farm.actor()
   WHERE st.station_id=selected_station AND st.organization_id=farm.company() AND st.status='ACTIVE'
   AND o.status='ACTIVE' AND m.status='ACTIVE' AND (m.scope_mode='ALL_COMPANY' OR EXISTS(
    SELECT 1 FROM farm.member_scopes s WHERE s.membership_id=m.membership_id AND s.station_id=st.station_id
    AND s.valid_from<=now() AND (s.valid_until IS NULL OR s.valid_until>now())))) THEN
   RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;
 ELSIF NOT farm.can_read_unit(selected_unit) OR NOT EXISTS(
  SELECT 1 FROM farm.production_units u WHERE u.unit_id=selected_unit AND u.station_id=selected_station
  AND u.organization_id=farm.company()) THEN
  RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
 END IF;
 IF selected_kind IN ('alerts','station_alerts') THEN
  RETURN QUERY SELECT to_jsonb(x),x.triggered_at,x.alert_id::text FROM (
   SELECT a.alert_id,a.station_id,a.metric_code,a.alert_type,a.severity,a.status,a.title,a.message,a.triggered_at,
    CASE WHEN selected_kind='alerts' AND a.evidence->>'unit_id'=selected_unit::text THEN 'UNIT_EVIDENCE'
     WHEN selected_kind='alerts' THEN 'POINT_BINDING' ELSE NULL END AS association_basis,
    CASE WHEN selected_kind='alerts' THEN 'UNIT' ELSE 'STATION' END AS actual_scope
   FROM iot.alerts a WHERE a.station_id=selected_station
   AND (selected_kind='station_alerts' OR a.evidence->>'unit_id'=selected_unit::text OR EXISTS(
    SELECT 1 FROM farm.unit_point_bindings b WHERE b.unit_id=selected_unit
    AND b.point_id::text=a.evidence->>'point_id' AND b.valid_from<=a.triggered_at
    AND (b.valid_until IS NULL OR b.valid_until>a.triggered_at)))
   AND (selected_status IS NULL OR a.status=selected_status)
   AND (since_at IS NULL OR a.triggered_at>=since_at) AND (until_at IS NULL OR a.triggered_at<=until_at)
   AND (after_at IS NULL OR (a.triggered_at,a.alert_id)<(after_at,after_id::uuid))
   ORDER BY a.triggered_at DESC,a.alert_id DESC LIMIT page_size+1
  ) x ORDER BY x.triggered_at DESC,x.alert_id DESC;
 ELSE
  RETURN QUERY SELECT to_jsonb(x),x.generated_at,x.advice_id::text FROM (
   SELECT a.advice_id,a.station_id,a.batch_id,a.advice_type,a.severity,a.title,a.content,a.confidence,
    a.rule_version,a.model_name,a.model_version,a.review_status,a.valid_from,a.valid_until,a.generated_at,
    'BATCH_CONTEXT'::text AS association_basis
   FROM iot.decision_advice a WHERE a.station_id=selected_station AND a.review_status='APPROVED'
   AND a.valid_from<=now() AND (a.valid_until IS NULL OR a.valid_until>now())
   AND EXISTS(SELECT 1 FROM farm.cycle_batch_links l JOIN farm.unit_cycles c USING(cycle_id)
    WHERE l.batch_id=a.batch_id AND c.unit_id=selected_unit AND l.valid_until IS NULL)
   AND (since_at IS NULL OR a.generated_at>=since_at) AND (until_at IS NULL OR a.generated_at<=until_at)
   AND (after_at IS NULL OR (a.generated_at,a.advice_id::text)<(after_at,after_id))
   ORDER BY a.generated_at DESC,a.advice_id DESC LIMIT page_size+1
  ) x ORDER BY x.generated_at DESC,x.advice_id DESC;
 END IF;
END $$;
ALTER FUNCTION farm.iot_history_page(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) OWNER TO huahai_farm_iot_read_owner;
REVOKE ALL ON FUNCTION farm.iot_history_page(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.iot_history_page(text,uuid,uuid,text,timestamptz,timestamptz,timestamptz,text,integer) TO huahai_farm_runtime;
COMMIT;
