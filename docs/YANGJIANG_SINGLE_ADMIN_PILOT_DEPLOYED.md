# 阳江测试阶段 admin 单人办理配置

用户明确确认：测试阶段使用现有admin，不新增第二个管理员。

## 已部署范围

- MQTT010迁移与两个配置服务模块已更新，包SHA：
  a40e5e6549d4f63f8c0359ac652c2c91285077ec737d2c31c6a33dcd3f7f0121。
- 仅为指定阳江网关绑定admin临时单人审批权限，不全局取消独立审批。
- 授权最长30天，本次到期：2026-10-15 09:25:56+08。
- 撤销/到期/改归属/不再是未验收阳江现场/管理员失去规定角色等情况下，自审特例失效。
- 请求记录明确区分DUAL与PILOT_ADMIN，单人审批不是伪造第二位审核人。
- 设备凭证期限不得超过该授权期限；其他审批、TLS、ACL、数据来源隔离及标定要求不变。

## 新建待激活档案

- 基地：阳江设备联调点；station_code=yangjiang_field_01；类型MIXED；FIELD_UNVERIFIED。
- station_id：74cf36b1-516a-4568-a526-6023bb8d7807。
- 网关：ed1-yangjiang-01；gateway_id=c8f5e7bf-1904-43c9-8413-997b0fe61874。
- 网关状态PENDING，序列号、固件版本留空，未生成凭证。
- 土壤温度41301、土壤湿度41302两个逻辑指标档案，Modbus地址1，状态INACTIVE，未伪造标定。
- 原yangjiang_station_01模拟海水养殖基地保持TEST_GENERATOR/TEST_ONLY。

配置单人授权不等于绕过激活条件：网关仍须满足正常的标识/注册凭证要求，
传感器仍需实际读取和标定材料；当前PENDING状态不会允许执行账号签发。
后续应先完成这些材料和凭证，再由admin使用限定单人流程。

## 证据

- 本地相关回归71项通过、2项外部组件测试本轮未启用；没有把跳过视为通过。
- 发送 f-gz06x3firqzr0g0 成功。
- 部署 t-gz06x3fq3ar2s5c，2026-09-14 21:25:57 GMT-4，10秒Exit0。
- 独立复核 t-gz06x3g0u2w2i2o，21:29:09 GMT-4，Exit0。
- 校验010散列、两个源文件、旧模拟档案、新网关PENDING、两个指标INACTIVE、MQTT身份0。
- ACTIVE后台账号仍只有admin，未增加第二账号。原API/后台readyz为200，MQTT及定时服务active。
- 实际接收进程仍HUAI_MQTT_ALLOW_DEVICE_SOURCE=false。
- 服务器备份：/data/backups/huahai-yangjiang-admin-pilot-20260914，含数据库dump及两个旧源文件。

此次配置不是盒子实机验收，不是设备密码已签发，也没有解决证书签发出口超时问题。
