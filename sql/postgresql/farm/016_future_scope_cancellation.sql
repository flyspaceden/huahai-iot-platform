-- 未来授权取消后保留空时间区间，不将未来valid_from提前、不删除授权历史。
ALTER TABLE farm.member_scopes DROP CONSTRAINT member_scopes_check1;
ALTER TABLE farm.member_scopes ADD CONSTRAINT member_scopes_valid_interval CHECK(valid_until IS NULL OR valid_until>=valid_from);
