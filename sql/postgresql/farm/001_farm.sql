-- 新农户业务；只增加结构，不迁移旧微信、不登记期初、不改变设备额度。
CREATE SCHEMA IF NOT EXISTS farm;
CREATE UNIQUE INDEX IF NOT EXISTS farm_station_owner_uq ON iot.stations(organization_id,station_id);
CREATE UNIQUE INDEX IF NOT EXISTS farm_batch_station_uq ON iot.production_batches(station_id,batch_id);
CREATE TABLE farm.business_users (
 user_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), display_name text NOT NULL CHECK(btrim(display_name)<>''),
 status text NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','DISABLED')),
 linked_admin_user_id uuid UNIQUE REFERENCES iam.admin_users(user_id), version bigint NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE farm.wechat_identities (
 identity_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),user_id uuid NOT NULL REFERENCES farm.business_users,
 appid text NOT NULL,openid text NOT NULL,unionid text,created_at timestamptz NOT NULL DEFAULT now(),
 last_login_at timestamptz,UNIQUE(appid,openid)
);
CREATE TABLE farm.app_sessions (
 session_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),user_id uuid NOT NULL REFERENCES farm.business_users,
 scope_kind text NOT NULL CHECK(scope_kind IN ('IDENTITY','COMPANY')),organization_id uuid REFERENCES iot.organizations,
 token_hash text NOT NULL UNIQUE,family_id uuid NOT NULL,expires_at timestamptz NOT NULL,revoked_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),CHECK((scope_kind='COMPANY')=(organization_id IS NOT NULL))
);
CREATE TABLE farm.company_directory_settings (
 organization_id uuid PRIMARY KEY REFERENCES iot.organizations,public_join_enabled boolean NOT NULL DEFAULT false,
 public_summary text,version bigint NOT NULL DEFAULT 1,updated_by uuid REFERENCES farm.business_users
);
CREATE TABLE farm.company_join_requests (
 request_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 user_id uuid NOT NULL REFERENCES farm.business_users,note text,status text NOT NULL DEFAULT 'PENDING'
 CHECK(status IN ('PENDING','APPROVED','REJECTED','WITHDRAWN')),decided_by uuid REFERENCES farm.business_users,
 decided_at timestamptz,decision_note text,created_at timestamptz NOT NULL DEFAULT now(),version bigint NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX farm_pending_join_uq ON farm.company_join_requests(organization_id,user_id) WHERE status='PENDING';
CREATE TABLE farm.company_memberships (
 membership_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 user_id uuid NOT NULL REFERENCES farm.business_users,role_code text NOT NULL CHECK(role_code IN ('FARMER','MANAGER','COMPANY_ADMIN','PHOTO_MANAGER')),
 status text NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','SUSPENDED','LEFT')),
 scope_mode text NOT NULL DEFAULT 'SCOPED' CHECK(scope_mode IN ('SCOPED','ALL_COMPANY')),
 joined_at timestamptz NOT NULL DEFAULT now(),revoked_at timestamptz,version bigint NOT NULL DEFAULT 1,
 UNIQUE(organization_id,user_id),UNIQUE(organization_id,membership_id)
);
CREATE TABLE farm.site_settings (
 station_id uuid PRIMARY KEY,organization_id uuid NOT NULL,business_timezone text NOT NULL,
 farm_enabled_at timestamptz,version bigint NOT NULL DEFAULT 1,
 FOREIGN KEY(organization_id,station_id) REFERENCES iot.stations(organization_id,station_id)
);
CREATE TABLE farm.management_groups (
 group_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 name text NOT NULL,code text,status text NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','INACTIVE')),
 sort_order integer NOT NULL DEFAULT 0,version bigint NOT NULL DEFAULT 1,created_by uuid REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(organization_id,station_id,group_id),UNIQUE(organization_id,group_id),UNIQUE(station_id,code),
 FOREIGN KEY(organization_id,station_id) REFERENCES iot.stations(organization_id,station_id)
);
CREATE TABLE farm.production_units (
 unit_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,group_id uuid NOT NULL,
 unit_type text NOT NULL CHECK(unit_type IN ('POND','COOP','FIELD','OTHER')),name text NOT NULL,code text,
 area_value numeric(18,3),area_unit text,status text NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','INACTIVE')),
 version bigint NOT NULL DEFAULT 1,created_by uuid REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(organization_id,station_id,unit_id),UNIQUE(organization_id,unit_id),UNIQUE(station_id,code),
 FOREIGN KEY(organization_id,station_id,group_id) REFERENCES farm.management_groups(organization_id,station_id,group_id)
);
CREATE TABLE farm.warehouses (
 warehouse_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 station_id uuid,warehouse_type text NOT NULL CHECK(warehouse_type IN ('COMPANY','BASE')),name text NOT NULL,
 status text NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE','INACTIVE')),version bigint NOT NULL DEFAULT 1,
 UNIQUE(organization_id,warehouse_id),CHECK((warehouse_type='BASE')=(station_id IS NOT NULL)),
 FOREIGN KEY(organization_id,station_id) REFERENCES iot.stations(organization_id,station_id)
);
CREATE TABLE farm.member_scopes (
 scope_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,membership_id uuid NOT NULL,
 station_id uuid,group_id uuid,unit_id uuid,warehouse_id uuid,valid_from timestamptz NOT NULL DEFAULT now(),
 valid_until timestamptz,granted_by uuid NOT NULL REFERENCES farm.business_users,
 CHECK(num_nonnulls(station_id,group_id,unit_id,warehouse_id)=1),CHECK(valid_until IS NULL OR valid_until>valid_from),
 FOREIGN KEY(organization_id,membership_id) REFERENCES farm.company_memberships(organization_id,membership_id),
 FOREIGN KEY(organization_id,station_id) REFERENCES iot.stations(organization_id,station_id),
 FOREIGN KEY(organization_id,group_id) REFERENCES farm.management_groups(organization_id,group_id),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,warehouse_id) REFERENCES farm.warehouses(organization_id,warehouse_id)
);
CREATE TABLE farm.company_reviewers (
 assignment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 user_id uuid NOT NULL REFERENCES farm.business_users,valid_from timestamptz NOT NULL DEFAULT now(),valid_until timestamptz,
 assigned_by uuid NOT NULL REFERENCES farm.business_users,CHECK(valid_until IS NULL OR valid_until>valid_from)
);
CREATE UNIQUE INDEX farm_reviewer_current_uq ON farm.company_reviewers(organization_id,user_id) WHERE valid_until IS NULL;
CREATE TABLE farm.species (
 species_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid REFERENCES iot.organizations,
 category text NOT NULL CHECK(category IN ('AQUACULTURE','LIVESTOCK','POULTRY','CROP')),
 name text NOT NULL,code text NOT NULL,quantity_unit text NOT NULL,status text NOT NULL DEFAULT 'ACTIVE',
 version bigint NOT NULL DEFAULT 1,UNIQUE(organization_id,code)
);
CREATE TABLE farm.form_templates (
 template_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid REFERENCES iot.organizations,
 species_id uuid REFERENCES farm.species,category text NOT NULL,name text NOT NULL,
 status text NOT NULL DEFAULT 'ACTIVE',current_version integer NOT NULL DEFAULT 0
);
CREATE TABLE farm.form_template_versions (
 template_id uuid NOT NULL REFERENCES farm.form_templates,organization_id uuid REFERENCES iot.organizations,
 version integer NOT NULL,sections jsonb NOT NULL DEFAULT '[]',fields jsonb NOT NULL DEFAULT '[]',
 created_at timestamptz NOT NULL DEFAULT now(),created_by uuid NOT NULL REFERENCES farm.business_users,
 content_hash text NOT NULL,PRIMARY KEY(template_id,version)
);
CREATE TABLE farm.business_records (
 record_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 record_kind text NOT NULL CHECK(record_kind IN ('STOCK','SUPPLEMENT','TRANSFER','HARVEST','MORTALITY','FEED','CLOSE_CYCLE','OBSERVATION','PURCHASE','WAREHOUSE_TRANSFER','ISSUE','RETURN','ALLOCATION','PHOTO')),
 original_author_id uuid NOT NULL REFERENCES farm.business_users,current_revision_id uuid,
 current_version integer NOT NULL DEFAULT 0,created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(organization_id,record_id)
);
CREATE TABLE farm.record_revisions (
 revision_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,record_id uuid NOT NULL,
 revision_no integer NOT NULL,supersedes_revision_id uuid REFERENCES farm.record_revisions,
 operation text NOT NULL CHECK(operation IN ('CREATE','CORRECT','VOID')),occurred_at timestamptz NOT NULL,
 received_at timestamptz NOT NULL DEFAULT now(),business_date date,submitted_by uuid NOT NULL REFERENCES farm.business_users,
 reason text,payload_hash text NOT NULL,review_requirement text NOT NULL CHECK(review_requirement IN ('REQUIRED','EXEMPT','NONE')),
 UNIQUE(record_id,revision_no),UNIQUE(organization_id,revision_id),UNIQUE(record_id,revision_id),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
ALTER TABLE farm.business_records ADD CONSTRAINT current_revision_owner_fk FOREIGN KEY(record_id,current_revision_id)
 REFERENCES farm.record_revisions(record_id,revision_id) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE farm.record_reviews (
 review_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,revision_id uuid NOT NULL,
 reviewer_id uuid NOT NULL REFERENCES farm.business_users,decision text NOT NULL CHECK(decision IN ('VERIFIED','NEEDS_CORRECTION')),
 note text,reviewed_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
CREATE TABLE farm.command_receipts (
 receipt_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),scope_kind text NOT NULL CHECK(scope_kind IN ('IDENTITY','COMPANY')),
 organization_id uuid REFERENCES iot.organizations,actor_id uuid NOT NULL REFERENCES farm.business_users,
 client_command_id uuid NOT NULL,route_key text NOT NULL,payload_hash text NOT NULL,response jsonb NOT NULL,
 committed_at timestamptz NOT NULL DEFAULT now(),CHECK((scope_kind='COMPANY')=(organization_id IS NOT NULL))
);
CREATE UNIQUE INDEX farm_identity_command_uq ON farm.command_receipts(actor_id,client_command_id) WHERE scope_kind='IDENTITY';
CREATE UNIQUE INDEX farm_company_command_uq ON farm.command_receipts(organization_id,actor_id,client_command_id) WHERE scope_kind='COMPANY';
CREATE TABLE farm.command_records (
 receipt_id uuid NOT NULL REFERENCES farm.command_receipts,record_id uuid NOT NULL,organization_id uuid NOT NULL,
 position integer NOT NULL,PRIMARY KEY(receipt_id,record_id),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE TABLE farm.record_discrepancies (
 discrepancy_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,record_id uuid NOT NULL,
 revision_id uuid NOT NULL,resource_kind text NOT NULL,resource_id uuid NOT NULL,reason_code text NOT NULL,
 expected_value numeric(18,3),recorded_value numeric(18,3),difference numeric(18,3),status text NOT NULL DEFAULT 'OPEN'
 CHECK(status IN ('OPEN','RESOLVED')),created_at timestamptz NOT NULL DEFAULT now(),resolved_by uuid REFERENCES farm.business_users,
 resolution_revision_id uuid REFERENCES farm.record_revisions,
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id),
 FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
CREATE TABLE farm.unit_cycles (
 cycle_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,unit_id uuid NOT NULL,
 opened_at timestamptz NOT NULL,closed_at timestamptz,state text NOT NULL DEFAULT 'OPEN' CHECK(state IN ('OPEN','CLOSED','CONFLICT')),
 open_record_id uuid NOT NULL REFERENCES farm.business_records DEFERRABLE INITIALLY DEFERRED,close_record_id uuid REFERENCES farm.business_records,
 version bigint NOT NULL DEFAULT 1,UNIQUE(organization_id,station_id,cycle_id),UNIQUE(organization_id,cycle_id),
 FOREIGN KEY(organization_id,station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id)
);
CREATE UNIQUE INDEX farm_one_open_cycle_uq ON farm.unit_cycles(unit_id) WHERE state='OPEN';
CREATE TABLE farm.batch_profiles (
 batch_id uuid PRIMARY KEY,organization_id uuid NOT NULL,station_id uuid NOT NULL,species_id uuid REFERENCES farm.species,
 template_id uuid,template_version integer,created_from_record_id uuid NOT NULL REFERENCES farm.business_records,
 lineage_version bigint NOT NULL DEFAULT 1,lifecycle_issue_state text NOT NULL DEFAULT 'NONE' CHECK(lifecycle_issue_state IN ('NONE','CLOSURE_CONFLICT')),
 last_lifecycle_event_id uuid,version bigint NOT NULL DEFAULT 1,UNIQUE(organization_id,batch_id),
 FOREIGN KEY(organization_id,station_id) REFERENCES iot.stations(organization_id,station_id),
 FOREIGN KEY(station_id,batch_id) REFERENCES iot.production_batches(station_id,batch_id)
);
CREATE TABLE farm.production_events (
 revision_id uuid PRIMARY KEY,organization_id uuid NOT NULL,station_id uuid NOT NULL,event_type text NOT NULL,
 primary_cycle_id uuid,extra_values jsonb NOT NULL DEFAULT '{}',note text,
 FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id),
 FOREIGN KEY(organization_id,station_id,primary_cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id)
);
CREATE TABLE farm.production_event_lines (
 line_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),revision_id uuid NOT NULL REFERENCES farm.production_events,
 organization_id uuid NOT NULL,station_id uuid NOT NULL,cycle_id uuid NOT NULL,
 direction text NOT NULL CHECK(direction IN ('IN','OUT','OBSERVATION')),count_value numeric(18,3),weight_kg numeric(18,3),
 measurement_basis text NOT NULL CHECK(measurement_basis IN ('REPORTED','ESTIMATED','MEASURED')),
 CHECK(count_value IS NULL OR count_value>0),CHECK(weight_kg IS NULL OR weight_kg>0),
 FOREIGN KEY(organization_id,station_id,cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id)
);
CREATE TABLE farm.batch_intakes (
 intake_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 batch_id uuid NOT NULL,source_line_id uuid NOT NULL REFERENCES farm.production_event_lines,
 intake_kind text NOT NULL CHECK(intake_kind IN ('STOCK','SUPPLEMENT')),supplier_name text,source_reference text,
 arrival_at timestamptz NOT NULL,species_id uuid NOT NULL REFERENCES farm.species,
 FOREIGN KEY(organization_id,batch_id) REFERENCES farm.batch_profiles(organization_id,batch_id)
);
CREATE TABLE farm.lineage_edges (
 edge_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 revision_id uuid NOT NULL REFERENCES farm.record_revisions,from_cycle_id uuid NOT NULL,to_cycle_id uuid NOT NULL,
 source_line_id uuid NOT NULL REFERENCES farm.production_event_lines,target_line_id uuid NOT NULL REFERENCES farm.production_event_lines,
 occurred_at timestamptz NOT NULL,
 FOREIGN KEY(organization_id,station_id,from_cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id),
 FOREIGN KEY(organization_id,station_id,to_cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id)
);
CREATE TABLE farm.cycle_batch_links (
 link_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 cycle_id uuid NOT NULL,batch_id uuid NOT NULL,introduced_by_revision_id uuid NOT NULL REFERENCES farm.record_revisions,
 valid_from timestamptz NOT NULL,valid_until timestamptz,basis text NOT NULL CHECK(basis IN ('DIRECT','TRANSFER_CONTEXT')),
 UNIQUE(cycle_id,batch_id,introduced_by_revision_id),
 FOREIGN KEY(organization_id,station_id,cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id),
 FOREIGN KEY(organization_id,batch_id) REFERENCES farm.batch_profiles(organization_id,batch_id)
);
CREATE TABLE farm.unit_quantity_entries (
 entry_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,cycle_id uuid NOT NULL,
 revision_id uuid NOT NULL REFERENCES farm.record_revisions,line_id uuid NOT NULL REFERENCES farm.production_event_lines,
 count_delta numeric(18,3),weight_delta_kg numeric(18,3),effect text NOT NULL CHECK(effect IN ('APPLY','REVERSE')),
 reverses_entry_id uuid UNIQUE REFERENCES farm.unit_quantity_entries,occurred_at timestamptz NOT NULL,
 UNIQUE(revision_id,line_id,effect),
 FOREIGN KEY(organization_id,station_id,cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id)
);
CREATE TABLE farm.batch_lifecycle_events (
 lifecycle_event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,
 batch_id uuid NOT NULL,action text NOT NULL CHECK(action IN ('AUTO_COMPLETE','AUTO_REOPEN','CLOSURE_CONFLICT')),
 reason_code text NOT NULL,trigger_revision_id uuid NOT NULL REFERENCES farm.record_revisions,
 lineage_version bigint NOT NULL,relevant_cycles jsonb NOT NULL,basis_hash text NOT NULL,
 occurred_at timestamptz NOT NULL,computed_at timestamptz NOT NULL DEFAULT now(),UNIQUE(batch_id,action,basis_hash),
 FOREIGN KEY(organization_id,batch_id) REFERENCES farm.batch_profiles(organization_id,batch_id)
);
CREATE TABLE farm.feed_products (
 product_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 name text NOT NULL,brand text NOT NULL,specification text,unit_code text NOT NULL DEFAULT 'KG' CHECK(unit_code='KG'),
 status text NOT NULL DEFAULT 'ACTIVE',version bigint NOT NULL DEFAULT 1,UNIQUE(organization_id,product_id)
);
CREATE TABLE farm.feed_lots (
 lot_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,product_id uuid NOT NULL,lot_number text NOT NULL,
 manufactured_on date,expires_on date,supplier_name text,version bigint NOT NULL DEFAULT 1,UNIQUE(organization_id,lot_id),
 UNIQUE(organization_id,product_id,lot_number),CHECK(expires_on IS NULL OR manufactured_on IS NULL OR expires_on>=manufactured_on),
 FOREIGN KEY(organization_id,product_id) REFERENCES farm.feed_products(organization_id,product_id)
);
CREATE TABLE farm.inventory_documents (
 revision_id uuid PRIMARY KEY,organization_id uuid NOT NULL,document_type text NOT NULL CHECK(document_type IN ('PURCHASE','TRANSFER','ISSUE','RETURN')),
 note text,FOREIGN KEY(organization_id,revision_id) REFERENCES farm.record_revisions(organization_id,revision_id)
);
CREATE TABLE farm.inventory_line_keys (
 line_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,record_id uuid NOT NULL,
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE TABLE farm.inventory_line_versions (
 revision_id uuid NOT NULL REFERENCES farm.inventory_documents,line_id uuid NOT NULL REFERENCES farm.inventory_line_keys,
 organization_id uuid NOT NULL,lot_id uuid NOT NULL,quantity_kg numeric(18,3) NOT NULL CHECK(quantity_kg>0),
 from_warehouse_id uuid,to_warehouse_id uuid,recipient_group_id uuid,recipient_unit_id uuid,
 return_issue_line_id uuid,return_issue_revision_id uuid,return_allocation_id uuid,return_allocation_revision_id uuid,
 PRIMARY KEY(revision_id,line_id),FOREIGN KEY(organization_id,lot_id) REFERENCES farm.feed_lots(organization_id,lot_id),
 FOREIGN KEY(organization_id,from_warehouse_id) REFERENCES farm.warehouses(organization_id,warehouse_id),
 FOREIGN KEY(organization_id,to_warehouse_id) REFERENCES farm.warehouses(organization_id,warehouse_id),
 FOREIGN KEY(organization_id,recipient_group_id) REFERENCES farm.management_groups(organization_id,group_id),
 FOREIGN KEY(organization_id,recipient_unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(return_issue_revision_id,return_issue_line_id) REFERENCES farm.inventory_line_versions(revision_id,line_id)
);
CREATE TABLE farm.inventory_ledger (
 entry_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,warehouse_id uuid NOT NULL,lot_id uuid NOT NULL,
 revision_id uuid NOT NULL REFERENCES farm.record_revisions,line_id uuid NOT NULL REFERENCES farm.inventory_line_keys,
 quantity_delta_kg numeric(18,3) NOT NULL,effect text NOT NULL CHECK(effect IN ('APPLY','REVERSE')),
 reverses_entry_id uuid UNIQUE REFERENCES farm.inventory_ledger,occurred_at timestamptz NOT NULL,
 UNIQUE(revision_id,line_id,warehouse_id,effect),
 FOREIGN KEY(organization_id,warehouse_id) REFERENCES farm.warehouses(organization_id,warehouse_id),
 FOREIGN KEY(organization_id,lot_id) REFERENCES farm.feed_lots(organization_id,lot_id)
);
CREATE TABLE farm.material_allocations (
 revision_id uuid PRIMARY KEY REFERENCES farm.record_revisions,allocation_id uuid NOT NULL REFERENCES farm.business_records,
 organization_id uuid NOT NULL,source_issue_line_id uuid NOT NULL,source_binding_revision_id uuid NOT NULL,
 from_group_id uuid NOT NULL,to_unit_id uuid NOT NULL,lot_id uuid NOT NULL,quantity_kg numeric(18,3) NOT NULL CHECK(quantity_kg>0),
 UNIQUE(allocation_id,revision_id),
 FOREIGN KEY(source_binding_revision_id,source_issue_line_id) REFERENCES farm.inventory_line_versions(revision_id,line_id),
 FOREIGN KEY(organization_id,from_group_id) REFERENCES farm.management_groups(organization_id,group_id),
 FOREIGN KEY(organization_id,to_unit_id) REFERENCES farm.production_units(organization_id,unit_id),
 FOREIGN KEY(organization_id,lot_id) REFERENCES farm.feed_lots(organization_id,lot_id)
);
CREATE TABLE farm.material_uses (
 revision_id uuid NOT NULL REFERENCES farm.record_revisions,use_line_no integer NOT NULL,organization_id uuid NOT NULL,
 feeding_event_revision_id uuid NOT NULL REFERENCES farm.production_events,issue_line_id uuid NOT NULL,allocation_id uuid,
 allocation_revision_id uuid,source_binding_revision_id uuid NOT NULL,lot_id uuid NOT NULL,
 quantity_kg numeric(18,3) NOT NULL CHECK(quantity_kg>0),PRIMARY KEY(revision_id,use_line_no),
 FOREIGN KEY(source_binding_revision_id,issue_line_id) REFERENCES farm.inventory_line_versions(revision_id,line_id),
 FOREIGN KEY(allocation_id,allocation_revision_id) REFERENCES farm.material_allocations(allocation_id,revision_id),
 FOREIGN KEY(organization_id,lot_id) REFERENCES farm.feed_lots(organization_id,lot_id)
);
CREATE TABLE farm.unit_geometry_versions (
 geometry_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,unit_id uuid NOT NULL,
 version bigint NOT NULL,shape jsonb NOT NULL,coordinate_system text NOT NULL CHECK(coordinate_system IN ('WGS84','GCJ02')),
 accuracy_m numeric(18,3),source text NOT NULL,valid_from timestamptz NOT NULL,valid_until timestamptz,
 created_by uuid NOT NULL REFERENCES farm.business_users,UNIQUE(unit_id,version),
 FOREIGN KEY(organization_id,unit_id) REFERENCES farm.production_units(organization_id,unit_id)
);
CREATE TABLE farm.unit_point_bindings (
 binding_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,station_id uuid NOT NULL,unit_id uuid NOT NULL,
 point_id uuid NOT NULL REFERENCES iot.measurement_points(point_id),valid_from timestamptz NOT NULL DEFAULT now(),valid_until timestamptz,
 version bigint NOT NULL DEFAULT 1,
 FOREIGN KEY(organization_id,station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id)
);
CREATE TABLE farm.media_assets (
 asset_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL REFERENCES iot.organizations,
 uploaded_by uuid NOT NULL REFERENCES farm.business_users,client_asset_id uuid NOT NULL,object_key text,sha256 text,
 content_type text NOT NULL,byte_size bigint NOT NULL,upload_state text NOT NULL DEFAULT 'PENDING'
 CHECK(upload_state IN ('PENDING','UPLOADED','VERIFIED','FAILED')),created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(organization_id,uploaded_by,client_asset_id),UNIQUE(organization_id,asset_id)
);
CREATE TABLE farm.photo_records (
 photo_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,asset_id uuid NOT NULL,record_id uuid NOT NULL UNIQUE,
 capture_kind text NOT NULL CHECK(capture_kind IN ('CAMERA','ALBUM')),capture_at timestamptz,time_source text NOT NULL,
 latitude numeric(9,6),longitude numeric(9,6),coordinate_system text,accuracy_m numeric(18,3),current_assignment_id uuid,
 FOREIGN KEY(organization_id,asset_id) REFERENCES farm.media_assets(organization_id,asset_id),
 FOREIGN KEY(organization_id,record_id) REFERENCES farm.business_records(organization_id,record_id)
);
CREATE TABLE farm.photo_content_revisions (
 revision_id uuid PRIMARY KEY REFERENCES farm.record_revisions,organization_id uuid NOT NULL,photo_id uuid NOT NULL REFERENCES farm.photo_records,
 category_code text NOT NULL,note text,effective_capture_at timestamptz,time_basis text NOT NULL
);
CREATE TABLE farm.photo_assignment_revisions (
 assignment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,photo_id uuid NOT NULL REFERENCES farm.photo_records,
 revision_id uuid REFERENCES farm.record_revisions,assignment_version integer NOT NULL,station_id uuid,unit_id uuid,cycle_id uuid,
 state text NOT NULL CHECK(state IN ('UNASSIGNED','UNIT_CYCLE','RETRACTED')),method text NOT NULL CHECK(method IN ('AUTO','MANUAL')),
 geometry_version_id uuid REFERENCES farm.unit_geometry_versions,rule_version text,reason text,created_by uuid REFERENCES farm.business_users,
 created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(photo_id,assignment_version),
 FOREIGN KEY(organization_id,station_id,unit_id) REFERENCES farm.production_units(organization_id,station_id,unit_id),
 FOREIGN KEY(organization_id,station_id,cycle_id) REFERENCES farm.unit_cycles(organization_id,station_id,cycle_id)
);
ALTER TABLE farm.photo_records ADD CONSTRAINT photo_assignment_fk FOREIGN KEY(current_assignment_id) REFERENCES farm.photo_assignment_revisions;
CREATE TABLE farm.photo_batch_contexts (
 assignment_id uuid NOT NULL REFERENCES farm.photo_assignment_revisions,organization_id uuid NOT NULL,batch_id uuid NOT NULL,basis text NOT NULL,
 PRIMARY KEY(assignment_id,batch_id),FOREIGN KEY(organization_id,batch_id) REFERENCES farm.batch_profiles(organization_id,batch_id)
);
CREATE TABLE farm.record_media_links (
 revision_id uuid NOT NULL REFERENCES farm.record_revisions,organization_id uuid NOT NULL,asset_id uuid NOT NULL,
 purpose text NOT NULL,position integer NOT NULL,PRIMARY KEY(revision_id,asset_id,purpose),
 FOREIGN KEY(organization_id,asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
CREATE TABLE farm.document_jobs (
 job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,created_by uuid NOT NULL REFERENCES farm.business_users,
 client_job_id uuid NOT NULL,name text NOT NULL,state text NOT NULL DEFAULT 'QUEUED'
 CHECK(state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED')),result_asset_id uuid,error_code text,
 created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(organization_id,created_by,client_job_id),
 FOREIGN KEY(organization_id,result_asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
CREATE TABLE farm.document_job_items (
 job_id uuid NOT NULL REFERENCES farm.document_jobs,organization_id uuid NOT NULL,asset_id uuid NOT NULL,position integer NOT NULL,
 PRIMARY KEY(job_id,position),FOREIGN KEY(organization_id,asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
CREATE TABLE farm.counting_jobs (
 job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),organization_id uuid NOT NULL,created_by uuid NOT NULL REFERENCES farm.business_users,
 client_job_id uuid NOT NULL,input_asset_id uuid NOT NULL,state text NOT NULL DEFAULT 'QUEUED'
 CHECK(state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED')),model_version text,result jsonb,output_asset_id uuid,error_code text,
 created_at timestamptz NOT NULL DEFAULT now(),UNIQUE(organization_id,created_by,client_job_id),
 FOREIGN KEY(organization_id,input_asset_id) REFERENCES farm.media_assets(organization_id,asset_id)
);
CREATE INDEX farm_quantity_cycle_idx ON farm.unit_quantity_entries(organization_id,cycle_id,occurred_at);
CREATE INDEX farm_inventory_balance_idx ON farm.inventory_ledger(organization_id,warehouse_id,lot_id,occurred_at);
CREATE INDEX farm_revision_received_idx ON farm.record_revisions(organization_id,received_at,revision_id);
CREATE INDEX farm_discrepancy_open_idx ON farm.record_discrepancies(organization_id,status,created_at);
CREATE INDEX farm_photo_directory_idx ON farm.photo_records(organization_id,capture_at,photo_id);
CREATE INDEX farm_scope_membership_idx ON farm.member_scopes(organization_id,membership_id);

CREATE FUNCTION farm.actor() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('farm.actor_id',true),'')::uuid $$;
CREATE FUNCTION farm.company() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('farm.organization_id',true),'')::uuid $$;
-- GUC仅由认证后服务端设置；客户端不具备数据库连接或执行SQL的入口。
DO $$ DECLARE t record; BEGIN
 FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='farm' LOOP
  EXECUTE format('ALTER TABLE farm.%I ENABLE ROW LEVEL SECURITY',t.tablename);
  EXECUTE format('ALTER TABLE farm.%I FORCE ROW LEVEL SECURITY',t.tablename);
  IF t.tablename NOT IN ('business_users','wechat_identities','app_sessions','command_receipts','company_directory_settings','company_join_requests','company_memberships','species','form_templates','form_template_versions') THEN
   EXECUTE format('CREATE POLICY company_boundary ON farm.%I USING(organization_id=farm.company()) WITH CHECK(organization_id=farm.company())',t.tablename);
  END IF;
 END LOOP;
END $$;
CREATE POLICY user_boundary ON farm.business_users USING(user_id=farm.actor() OR
 EXISTS(SELECT 1 FROM farm.company_memberships m WHERE m.user_id=business_users.user_id AND m.organization_id=farm.company()))
 WITH CHECK(user_id=farm.actor());
CREATE POLICY trusted_admin_link ON farm.business_users FOR SELECT USING(linked_admin_user_id=nullif(current_setting('farm.admin_id',true),'')::uuid);
CREATE POLICY identity_boundary ON farm.wechat_identities USING(user_id=farm.actor()) WITH CHECK(user_id=farm.actor());
CREATE POLICY session_boundary ON farm.app_sessions USING(user_id=farm.actor() OR token_hash=current_setting('farm.token_hash',true)) WITH CHECK(user_id=farm.actor());
CREATE POLICY membership_boundary ON farm.company_memberships USING(user_id=farm.actor() OR organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
CREATE POLICY receipt_boundary ON farm.command_receipts USING(actor_id=farm.actor() AND (organization_id IS NULL OR organization_id=farm.company())) WITH CHECK(actor_id=farm.actor() AND (organization_id IS NULL OR organization_id=farm.company()));
CREATE POLICY directory_boundary ON farm.company_directory_settings USING(public_join_enabled OR organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
CREATE POLICY join_boundary ON farm.company_join_requests USING(user_id=farm.actor() OR organization_id=farm.company()) WITH CHECK(user_id=farm.actor() OR organization_id=farm.company());
CREATE POLICY species_boundary ON farm.species USING(organization_id IS NULL OR organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
CREATE POLICY template_boundary ON farm.form_templates USING(organization_id IS NULL OR organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
CREATE POLICY template_version_boundary ON farm.form_template_versions USING(organization_id IS NULL OR organization_id=farm.company()) WITH CHECK(organization_id=farm.company());
REVOKE ALL ON SCHEMA farm FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA farm FROM PUBLIC;
DO $$ BEGIN
 IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname='huahai_farm_runtime') THEN
  GRANT USAGE ON SCHEMA farm,iot TO huahai_farm_runtime;
  GRANT SELECT,INSERT,UPDATE ON ALL TABLES IN SCHEMA farm TO huahai_farm_runtime;
  GRANT SELECT ON iot.organizations,iot.stations,iot.production_batches,iot.measurement_points TO huahai_farm_runtime;
  GRANT INSERT,UPDATE ON iot.production_batches TO huahai_farm_runtime;
  GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA farm TO huahai_farm_runtime;
 END IF;
END $$;
