# 传感器配置功能暂停交接

按用户要求，在最后一项云命令终结后暂停。数据库准备已落地，应用尚未切换。

暂停前17:49 EDT只读检查：现有主API、后台、MQTT接收均active，readyz成功。没有本任务仍在执行的部署命令。

## 已完成

- 独立开发工作区：sensor-config；独立发布集成工作区：sensor-release-20260917。
- 新功能候选5a2951c；集成已在线水产提交后为bc1779a，保留真实水产配置和30秒刷新入口。
- 本地候选测试和构建通过；集成前端180项通过，主代理补跑接口/部署24项通过（3项外部PG跳过）。账号工具主代理8项通过。
- 云端备份：`/data/backups/huahai-sensor-config-5a2951c-20260917`，程序/配置与可读取的PostgreSQL dump保留。
- 12项sensor_cfg迁移已应用；38个候选源码在私有发布目录完成校验，尚未覆盖运行代码。
- 3个非登录系统账号、4个受限PostgreSQL账号、1个TDengine非root账号已创建；数据库账号登录已验证。
- TDengine通道表已建立，未写入测试采样。旧账号/密码未更改；公网端口和安全组未更改。

## 账号用途

| 类别 | 账号/角色 | 状态与用途 |
|---|---|---|
| 后台用户 | 原admin | 保持原状，仍是日常后台登录账号 |
| Linux | huahai-config-control | 配置分发/下载，nologin，无新sudo权限 |
| Linux | huahai-channel-worker | 通道数据持久化，nologin |
| Linux | huahai-document-worker | 可选说明书识别，nologin |
| PostgreSQL | huahai_sensor_control_login → huahai_config_dispatch | 配置控制RPC |
| PostgreSQL | huahai_sensor_channel_login → huahai_worker | 数据持久化职责 |
| PostgreSQL | huahai_sensor_document_login → huahai_sensor_document_worker | 资料识别队列职责 |
| PostgreSQL | huahai_sensor_release_login → huahai_release_operator | 发布登记和首次设备健康基线 |
| TDengine | huahai_sensor_writer | 非root、SYSINFO=0；社区版仍有实例级业务数据权限，已获测试阶段授权 |
| MQTT Broker | huahai-config-control | 尚未创建；仅私有密码文件已准备，不能称为已可登录 |

系统账号用于程序，不需要用户日常手工登录。密码仅在服务器私有文件中，未放入Git或聊天；后续不应重新生成或覆盖。PostgreSQL新账号不是超级用户；业务RPC权限联调仍需完成。既有huahai_runtime角色仍保留其旧继承权限。

## 尚未完成

1. 创建并验证MQTT控制身份和设备精确ACL；配置控制密钥、环境文件及服务。
2. 安装启动新服务、验证配置下发/回执与V2持久化，然后切换运行代码。
3. 备份并窄合并双层Nginx规则，发布后台/大屏，验证旧水产与V1采集没有回归。
4. 配置用户指定的视觉服务，测试真实图片识别；当前没有真实模型调用。
5. 实际ED1首次安装通用程序，验证冷启动、断网/断电恢复、升级回退、多传感器和容量。
6. 正式生产的TDengine权限隔离、长期凭据轮换、续期完整演练及永久失败数据处置。

详细命令ID、摘要及失败排查记录见`SENSOR_CONFIG_CLOUD_PREFLIGHT_20260917.md`。Git未推送，远端CI未运行；不能称为整套系统已上线。
