-- 微信openid只来自服务端code exchange，GUC仅供可信服务内查询。
CREATE POLICY verified_wechat_lookup ON farm.wechat_identities FOR SELECT
 USING(appid=current_setting('farm.wechat_appid',true) AND openid=current_setting('farm.wechat_openid',true));
