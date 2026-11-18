-- 旧标定候选的审批约束由结构属主以 SECURITY DEFINER 执行。
BEGIN;

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_trigger t
        JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgrelid = 'iot.sensor_calibration_candidates'::regclass
          AND t.tgname = 'calibration_candidate_checker_guard'
          AND t.tgfoid = 'iot.enforce_calibration_candidate_checker()'::regprocedure
          AND p.prosecdef
          AND p.proowner = 'huahai_schema_owner'::regrole
    ) OR has_function_privilege('huahai_schema_owner', 'iam.admin_can_self_approve(uuid)', 'EXECUTE') THEN
        RAISE EXCEPTION '164 旧标定候选触发器或授权基线不匹配';
    END IF;
END $migration$;

GRANT EXECUTE ON FUNCTION iam.admin_can_self_approve(uuid) TO huahai_schema_owner;

COMMIT;
