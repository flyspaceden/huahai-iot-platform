-- 保留能力与RLS边界；避免UUID列转text导致逐行执行昂贵的权限判断。
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE OR REPLACE FUNCTION admin_rpc.get_station(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.stations%ROWTYPE; identifier_uuid uuid;
BEGIN
  PERFORM iam.require_capability('station.read');
  -- 旧id::text仅匹配小写、带连字符的规范UUID；其他输入仍只按原始code匹配。
  IF identifier ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
    identifier_uuid:=identifier::uuid;
  END IF;
  SELECT * INTO item FROM iot.stations
  WHERE station_id = identifier_uuid OR station_code = identifier LIMIT 1;
  IF item.station_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.station_json(item);
END
$$;

CREATE OR REPLACE FUNCTION admin_rpc.get_gateway(identifier TEXT)
RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, admin_rpc, iam, iot AS $$
DECLARE item iot.gateways%ROWTYPE; identifier_uuid uuid;
BEGIN
  PERFORM iam.require_capability('gateway.read');
  IF identifier ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
    identifier_uuid:=identifier::uuid;
  END IF;
  SELECT * INTO item FROM iot.gateways
  WHERE gateway_id = identifier_uuid OR gateway_code = identifier LIMIT 1;
  IF item.gateway_id IS NULL THEN RETURN NULL; END IF;
  RETURN admin_rpc.gateway_json(item);
END
$$;
-- CREATE OR REPLACE保留既有owner/ACL；不修改角色、策略、超时或返回结构。
COMMIT;
