# MQTT 与已发布水产版本整合

2026-09-07。独立工作树 huahai-iot-platform-mqtt-release，分支 codex/mqtt-release-integration。

## 冻结输入

- MQTT：0ed3772（含9c8dbca审批和81a3430后台入口）。
- 已发布水产：54f729ede39046d79909922424b1ed0798c0479e。
- 不取水产正在开发的022真实预警配置，不修改其他任务工作树。

## 合并处理

两处Nginx add/add冲突均按功能并集合并：后台白名单保留MQTT和水产精确路由且default拒绝仅一条；公共API允许列表保留aquaculture只读查询。共用管理API同时安装两套接口，不移除已有登录、CSRF、作用域依赖。App新增MQTT菜单同时保留水产入口。

scripts/verify_mqtt_release_integration.py只读核验已发布manifest对应源文件和大屏静态文件、额外水产后台组件，共20文件保持原值；共用API用AST比较，剔除MQTT新增导入和安装语句后与已发布水产完全一致。合并后台包重新build:api，不复用水产旧bundle的哈希；旧aquaculture-release-manifest保留为历史证据，不能当新发布包清单。

## 主审验证

- 后台147项前端测试通过，TypeScript/Vite build:api成功。
- 整合全量Python：580 passed / 10 skipped，114.82秒。跳过包括8项既有独立管理数据库变体、1项水产独立PG变体、1项真实TDengine变体。水产PG另用新建隔离数据库复测，结果在收尾记录。
- MQTT完整迁移测试使用本整合树全局004–021加mqtt001–006，真实Broker审批及故障恢复均随全量执行。
- 20文件内容及共享API语义保留检查通过；没有整目录覆盖线上。
- 水产独立PG变体已另在新建 huahai_aquaculture_test_mqtt_release_20260907 数据库实测通过1项，验证持久化/RLS/幂等/公共投影；不是修改已有演示库。测试后只清理该新建数据库。

## 发布边界

这只是可审查的本地整合候选，不是上线状态。后续必须以新候选明确的成员/hash与线上原值核对，完成依赖和证书机制验收后分阶段部署；不能直接把工作树拷到服务器。现有10011和数据端口不改动。

证书校验、受限分发、generation原子切换、固定Broker重载、实际新连接指纹核对、失败回退、周期补偿和到期告警属于独立门禁。仅有预检脚本或网站Certbot续期不等于IoT自动续期已完成。
