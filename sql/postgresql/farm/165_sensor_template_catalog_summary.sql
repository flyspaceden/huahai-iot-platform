BEGIN;

CREATE FUNCTION admin_rpc.sensor_template_catalog_summary(target_organization uuid)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot
AS $$
BEGIN
  PERFORM iam.require_capability('sensor.read');
  IF target_organization IS NULL OR NOT iam.capability_allows(target_organization, NULL) THEN
    RAISE EXCEPTION 'HUAI_REASON:RESOURCE_NOT_FOUND';
  END IF;

  RETURN jsonb_build_object(
    'published', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'organization_id', organization_id,
        'manufacturer', manufacturer,
        'model_name', model_name,
        'template', canonical_template
      ) ORDER BY template_id, version DESC)
      FROM iot.sensor_template_versions
      WHERE organization_id = target_organization
    ), '[]'::jsonb),
    'drafts', coalesce((
      SELECT jsonb_agg(jsonb_build_object(
        'draft_id', draft_id,
        'organization_id', organization_id,
        'manufacturer', manufacturer,
        'model_name', model_name,
        'unresolved_issues', unresolved_issues,
        'status', status
      ) ORDER BY created_at DESC, draft_id)
      FROM iot.sensor_template_drafts
      WHERE organization_id = target_organization AND status = 'DRAFT'
    ), '[]'::jsonb)
  );
END
$$;

ALTER FUNCTION admin_rpc.sensor_template_catalog_summary(uuid) OWNER TO huahai_admin_data_rpc_owner;
REVOKE ALL ON FUNCTION admin_rpc.sensor_template_catalog_summary(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admin_rpc.sensor_template_catalog_summary(uuid) TO huahai_admin_login;

COMMIT;
