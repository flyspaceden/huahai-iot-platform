-- 养殖重做：投喂先记后核销。现场只记饲料与公斤，批号/领料来源事后通过更正投喂记录核销。
-- 与 material_uses 一样：按修订不可变、公司边界 RLS、运行角色只读写。
-- 回退：sql/baseline/next/rollback/002_farm_feed_record_lines_down.sql
BEGIN;
CREATE TABLE IF NOT EXISTS farm.feed_record_lines (
    revision_id uuid NOT NULL REFERENCES farm.production_events(revision_id),
    line_no integer NOT NULL CHECK (line_no >= 0),
    organization_id uuid NOT NULL,
    product_id uuid,
    feed_name text NOT NULL CHECK (length(feed_name) BETWEEN 1 AND 100),
    quantity_kg numeric(18,3) NOT NULL CHECK (quantity_kg > 0),
    PRIMARY KEY (revision_id, line_no),
    FOREIGN KEY (organization_id, product_id) REFERENCES farm.feed_products(organization_id, product_id)
);
COMMENT ON TABLE farm.feed_record_lines IS '未核销投喂：现场先记饲料与公斤，核销时以更正修订改为引用领料来源';
ALTER TABLE farm.feed_record_lines OWNER TO huahai_owner;
ALTER TABLE farm.feed_record_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE farm.feed_record_lines FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS company_boundary ON farm.feed_record_lines;
CREATE POLICY company_boundary ON farm.feed_record_lines
    USING (organization_id = farm.company()) WITH CHECK (organization_id = farm.company());
DROP TRIGGER IF EXISTS immutable_history ON farm.feed_record_lines;
CREATE TRIGGER immutable_history BEFORE DELETE OR UPDATE ON farm.feed_record_lines
    FOR EACH ROW EXECUTE FUNCTION farm.reject_history_mutation();
CREATE INDEX IF NOT EXISTS feed_record_lines_org_idx ON farm.feed_record_lines(organization_id);
REVOKE ALL ON farm.feed_record_lines FROM PUBLIC;
GRANT SELECT, INSERT ON farm.feed_record_lines TO huahai_farm_runtime;
COMMIT;
