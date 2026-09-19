# 2026-09-19 传感器配置发布恢复记录

从9月17日暂停点继续，不重建账号、不重新生成旧密码。开发树3ace401，发布集成树bc1779a，均未发现新的已跟踪文件改动；未知uv.lock继续保留且不纳入发布。

## 只读复核

- 水产任务确认9/17暂停后无线上操作或在途部署；本次共享发布窗口重新协调。
- `t-gz06xkh4vze445c`（2026-09-19T20:02:10Z）退出0：主API/admin/MQTT ingest均active，readyz成功；三项关键源码摘要与暂停点一致。
- MQTT域名当前解析为172.17.228.115，未改DNS、安全组或公网端口。
- 三个系统用户及控制/写入私有凭据仍存在，权限符合此前记录；没有输出密码内容。

## MQTT控制身份

- `t-gz06xkhoqsu2akg`（16:08:23 EDT）退出0：固定摘要的bootstrap工具先预检READY_NOT_APPLIED，再创建`huahai-config-control` Broker身份，结果CONFIGURED_NOT_STARTED。
- 仅授配置desired发布及hello/ack/reported订阅/接收，不授Broker管理。旧设备密码没有修改。
- 借用既有provision服务身份前停timer并等待oneshot自然结束；完成后恢复原timer。没有强行终止在途凭据任务。
- 账号创建结果不代表登录/服务/设备已验收，后续单独验证。

- `t-gz06xki1pmpwwzk`（16:12:24 EDT）退出0：以真实Linux服务用户连接，TLS CA/主机名校验、三项控制主题订阅通过，Broker管理主题订阅被拒绝；未发布控制命令。
- `f-gz06xkia2cjuk1s`：服务unit/非秘密env模板归档已暂存，SHA256为`32268a83a81b7a9acf3af747998342a256124cffc3510b076396ba42f35321c3`；尚未安装或启动unit。

## 当前阻塞与本地检查

随后实例清单连续为空；主代理刷新整个控制台后确认已转入阿里云登录页，账密字段为空。已请求用户重新登录，没有重复建账号或执行未确认的命令。没有本次在途云端变更。

本地继续准备固定bc1779a源码发布manifest及有备份/回退的安装器。主代理复核发现并要求修正：oneshot处于activating时的等待、锁内重验、失败回退时服务停止顺序、碰撞临时文件不得删除、以及完整暂存overlay中的无关文件不得误拒绝。这些安装器尚未执行，不影响线上旧代码。不能把未完成审查的脚本称为发布完成。

用户重新登录后继续。源码安装器完成上述修正，主代理额外修复回退等待新触发oneshot、回退失败不得恢复定时器、备份竞争不得覆盖他人审计、拒绝重定向健康页；15项独立测试及Ruff通过。
固定38项manifest SHA256为`619456b18bc28133273289f15b820a9844ee6acc55bde1d8cc1790968247170d`；工具包SHA256为`1cd1e28d476629d15124d51aece85a5cdb76fccce3aaa471d0cf32183fa5f54f`，安装器源码SHA256为`866e03c94a799e12553b1ade31c8e3d336fb443dc3689d8513092d9ced572130`。

## Nginx只读核验

- IoT：`t-gz06xkkd2qqnf28`退出0，路由map为`/etc/nginx/conf.d/01-huahai-admin-route-map.conf`（`04e63a21a5da203970dd020f4434ea431be5c0b41f67de5c6f25e5757038056f`），relay为`/etc/nginx/conf.d/huahai-iot-admin-relay.conf`（`be0f6d9851a96b93e2e76e8fc8a22e3e2b1c2e01ede502d339b9385216690341`），后者精确匹配aa418d9候选基线。
- 网站Python为3.6，第一只读检查因capture_output参数不支持失败，无写入；改用stdout/stderr PIPE后`t-gz06xklowtvkzk0`退出0。
- 网站全局map在`/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf`（`1ce907f3e5e9663b3966298f7001b072fb0b4b2adf11b1268b0613113f575ba3`）；站点vhost摘要仍为9/17的`2ad19215f9d6816bcbb53bfcda1ee1f40832b76b765db219c60bfd6eab0064a1`。保留现有80端口ACME和HTTPS重定向，以及443安全头和静态根。
