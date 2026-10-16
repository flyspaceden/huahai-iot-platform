-- 已确认：AUTO更正为另一可靠基地时修订当地拍摄日，保留原归属/日期版本。
-- 追加迁移，不改写已登记021；没有历史回填、没有表/角色授权扩大。
BEGIN;
CREATE OR REPLACE FUNCTION farm.freeze_photo_capture_date(target uuid,requested_cause text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE p record;old farm.photo_capture_date_revisions%ROWTYPE;result uuid;zone text;local_day date;why text;
BEGIN
 IF requested_cause NOT IN ('CREATE','AUTO_ASSIGN','EXPLICIT_CORRECTION') OR NOT EXISTS(
  SELECT 1 FROM farm.business_users u JOIN farm.company_memberships m USING(user_id)
  WHERE u.user_id=farm.actor() AND u.status='ACTIVE' AND m.organization_id=farm.company() AND m.status='ACTIVE'
 ) THEN RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN'; END IF;
 SELECT ph.*,br.current_revision_id,br.original_author_id,r.operation,r.submitted_by,
  r.xmin AS revision_xmin,c.effective_capture_at,coalesce(a.station_id,gu.station_id) AS station_id,
  a.assignment_id,a.method AS assignment_method,a.xmin AS assignment_xmin
 INTO p FROM farm.photo_records ph JOIN farm.business_records br USING(record_id)
 JOIN farm.record_revisions r ON r.revision_id=br.current_revision_id
 JOIN farm.photo_content_revisions c ON c.revision_id=r.revision_id
 LEFT JOIN farm.photo_assignment_revisions a ON a.assignment_id=ph.current_assignment_id
 LEFT JOIN farm.unit_geometry_versions g ON g.geometry_id=a.geometry_version_id AND g.organization_id=ph.organization_id
 LEFT JOIN farm.production_units gu ON gu.unit_id=g.unit_id AND gu.organization_id=ph.organization_id
 WHERE ph.organization_id=farm.company() AND ph.photo_id=target FOR UPDATE OF ph;
 IF NOT FOUND OR p.operation='VOID' THEN RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND'; END IF;
 IF requested_cause='CREATE' AND (p.operation<>'CREATE' OR p.revision_xmin<>pg_current_xact_id()::xid OR p.submitted_by<>farm.actor())
 OR requested_cause='AUTO_ASSIGN' AND (p.assignment_method IS DISTINCT FROM 'AUTO' OR p.assignment_xmin IS DISTINCT FROM pg_current_xact_id()::xid)
 OR requested_cause='EXPLICIT_CORRECTION' AND (p.operation<>'CORRECT' OR p.revision_xmin<>pg_current_xact_id()::xid OR p.submitted_by<>farm.actor()
  OR NOT(p.original_author_id=farm.actor() OR EXISTS(SELECT 1 FROM farm.company_reviewers m
   WHERE m.user_id=farm.actor() AND m.organization_id=farm.company() AND m.valid_from<=now()
    AND (m.valid_until IS NULL OR m.valid_until>now())))) THEN
  RAISE EXCEPTION 'HUAI_REASON:SCOPE_FORBIDDEN';
 END IF;
 SELECT * INTO old FROM farm.photo_capture_date_revisions WHERE capture_date_id=p.current_capture_date_id;
 -- NULL指针是升级前的旧图；普通后台重试不启用历史日期追算。
 IF old.capture_date_id IS NULL AND requested_cause='AUTO_ASSIGN' THEN RETURN NULL; END IF;
 -- 可靠AUTO归属跨基地时按正确基地生成新日期版本；同基地设置变化和未知基地不移动旧日。
 IF old.capture_local_date IS NOT NULL AND requested_cause<>'EXPLICIT_CORRECTION'
 AND (requested_cause<>'AUTO_ASSIGN' OR p.station_id IS NULL OR p.station_id IS NOT DISTINCT FROM old.station_id)
 THEN RETURN old.capture_date_id; END IF;
 IF old.revision_id=p.current_revision_id AND old.assignment_id IS NOT DISTINCT FROM p.assignment_id THEN RETURN old.capture_date_id; END IF;
 IF p.station_id IS NOT NULL THEN
  SELECT business_timezone INTO zone FROM farm.site_settings WHERE organization_id=farm.company() AND station_id=p.station_id;
 END IF;
 IF p.effective_capture_at IS NULL THEN why:='CAPTURE_TIME_UNKNOWN';
 ELSIF p.station_id IS NULL THEN why:='BASE_UNKNOWN';
 ELSIF zone IS NULL OR NOT EXISTS(SELECT 1 FROM pg_catalog.pg_timezone_names WHERE name=zone) THEN zone:=NULL;why:='BASE_TIME_ZONE_UNKNOWN';
 ELSE
  local_day:=(p.effective_capture_at AT TIME ZONE zone)::date;
  IF local_day<DATE '0001-01-01' OR local_day>DATE '9999-12-31' THEN RAISE EXCEPTION 'HUAI_REASON:CAPTURE_DATE_INVALID'; END IF;
  why:='BASE_CAPTURE_TIME';
 END IF;
 INSERT INTO farm.photo_capture_date_revisions(organization_id,photo_id,revision_id,assignment_id,date_version,
  station_id,captured_at,time_zone,capture_local_date,basis,cause,created_by)
 VALUES(farm.company(),target,p.current_revision_id,p.assignment_id,coalesce(old.date_version,0)+1,
  p.station_id,p.effective_capture_at,zone,local_day,why,requested_cause,farm.actor()) RETURNING capture_date_id INTO result;
 UPDATE farm.photo_records SET current_capture_date_id=result WHERE photo_id=target;
 RETURN result;
END $$;
ALTER FUNCTION farm.freeze_photo_capture_date(uuid,text) OWNER TO huahai_farm_photo_date_owner;
REVOKE ALL ON FUNCTION farm.freeze_photo_capture_date(uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION farm.freeze_photo_capture_date(uuid,text) TO huahai_farm_runtime;
COMMIT;
