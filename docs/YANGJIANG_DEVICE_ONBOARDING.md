# 阳江 V1 设备接入准备

后续更新：用户已选择测试阶段使用admin。限定单人规则及待激活档案已部署，
见 YANGJIANG_SINGLE_ADMIN_PILOT_DEPLOYED.md。下方账号选择待定的文字为此前检查记录。

用户已确认基地归属：阳江。
2026-09-14 20:50:54 GMT-4，只读云助手 t-gz06x3cm0dg79j4，Exit0：

- 当前阳江档案：yangjiang_station_01，阳江海水养殖基地，AQUACULTURE，TEST_GENERATOR/TEST_ONLY，未验收。
- 当前组织：华海AI农业物联网，ADMIN_MANAGED/FIELD_UNVERIFIED，ACTIVE。
- ACTIVE后台账号仅admin；MQTT身份数量0。

不把模拟档案及历史观测重新标记成真实数据。现场联调档案需独立建立，并保持FIELD_UNVERIFIED。
不猜测准确GPS、盒子固件版本、设备序列号、校准证据或土壤湿度单位。
身份签发还受当前双账号申请/独立审批规则约束；不得创建虚假审批证据或冒充另一位审核者。
新增账号或改变该安全规则，需要用户明确选择。

硬件资料已支持9600/8N1、地址1、03功能码读取USR-SS010-TH；负温度编码与湿度单位仍待核验。
device_probe.py可用于只读收集固件/TLS能力，再确定设备上传适配。main.py仍只进行本地采集。
新增消息ID与时间模块的组合回归62项通过，未做实机验收。
