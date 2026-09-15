# 简化设备管理发布记录

## 2026-09-15 14:40–14:54 GMT-4 登录后补验收

用户登录后复现MQTT页面404：外网和内网Nginx路由白名单均遗漏MQTT管理路径。
管理API直连返回401，证明认证仍在。已只追加四条GET/POST MQTT路径，未替换鱼类AI等其他路由。
- 外网文件：/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf。
  成功备份：/data/backups/huahai-mqtt-routes-edge-20260915-v2。
  新SHA256：1ce907f3e5e9663b3966298f7001b072fb0b4b2adf11b1268b0613113f575ba3。
  首次用了系统Python3.6，因capture_output不兼容失败；配置已在异常处理内恢复，未重载。
  改用已安装/usr/bin/python3.11后nginx -t及reload成功。
- 内网文件：/etc/nginx/conf.d/01-huahai-admin-route-map.conf。
  备份：/data/backups/huahai-mqtt-routes-relay-20260915。
  新SHA256：04e63a21a5da203970dd020f4434ea431be5c0b41f67de5c6f25e5757038056f。
  云助手14:49:15完成，Exit0，nginx -t及reload成功。
- 公网匿名GET现返回401 JSON AUTH_SESSION_REQUIRED，而非Nginx404。
- 已登录admin页面正常读取“直接管理已启用”。

随后只读检查t-gz06x60zi3pn9q8确认阳江现场基地实际为INACTIVE（此前文档以为已启用不准确），
导致source policy为空、页面显示只能查看。已通过正常后台状态表单启用yangjiang_field_01，
页面显示已启用，MQTT提交表单变为可用。没有改变模拟基地。
已选择ed1-yangjiang-01并填写用途；最终创建设备凭据提交留给用户，尚无接入申请或设备账号。
页面“消息接收服务尚未发布”仍来自mqtt_admin.py硬编码deployment_ready=False，属于待修显示问题，
不能用此提示推翻已经实机验证的公网TCP/TLS，也不能把TCP/TLS通过当成MQTT账号验收。

新增scripts/patch_mqtt_admin_route_map.py及2项测试，验证仅追加指定路径、保留其他路由及幂等。

用户已确认备份、部署及启用直接管理与未标定真实设备接入。

## 代码与制品

- 功能提交：4f0c103（本地提交，未推送/未跑远程CI）。
- 后端包：release/simple-device-management-20260915.tar.gz，14321字节。
- SHA256：cc4990b5af0d6de6a6417220c396ca75ac425a29d58a60e2395415f9432c6903。
- 安装器：scripts/install_simple_management_release.py。
- 安装器SHA256：5a5619d2c5b33763654ab8131876dc7939ee2c6225884c99199bcd16de7aff73。
- 前端包SHA256：50bdd1c9f4217d6e997a798af233ea0a2065d41732191e4e7f3cd3d65ff6138c。
- 新前端资产：index-CZs-dJt4.js、index-wiBywWXE.css。

## 实际执行

- IoT ECS：i-7xvg1vup3yrr8lq2nzoc，172.17.228.115。
- 只读预检t-gz06x47n7pvk7i8，2026-09-15 02:38:47 GMT-4，Exit0。
  三个源码基线哈希一致，MQTT001–010已应用，MQTT身份0。
- 包上传f-gz06x47yryoxnnk；安装器上传f-gz06x482ez8po1s；均成功。
- 部署t-gz06x488jxvcwsg，02:45:40 GMT-4，15秒，Exit0。
  数据库pg_dump已保存且pg_restore列表校验通过；应用011/012并登记校验和。
- 备份目录：/data/backups/huahai-simple-management-20260915。
- 数据库simple_device_management.enabled=true。
- systemd新增drop-in：/etc/systemd/system/huahai-mqtt-ingest.service.d/zzzzz-simple-management.conf。
  最后加载备份目录内enabled.env，DEVICE及UNCALIBRATED_DEVICE两个开关true。
- 独立核查t-gz06x48j2cyl9mo，02:48:42 GMT-4，Exit0。
  新源码与迁移校验和一致；8080/8081 readyz正常；实际ingest进程开关true；
  模拟阳江仍TEST_GENERATOR/TEST_ONLY，MQTT身份仍0。
- 网站ECS8.163.16.32：原前端备份至/data/backups/huahai-simple-admin-20260915/api-before。
  发布到/var/www/huahai-iot-admin/dist/api，保留旧哈希资产，原子替换index.html。
  公网入口已引用新JS；没有改Nginx、证书、数据库公网端口或大屏访问限制。

## 验证边界与下一步

本地119项后端回归（含真实隔离PostgreSQL）与17项页面测试通过，前端构建通过。
云端迁移、进程和静态资源发布已完成。浏览器登录页正常加载。
用此前提供的admin凭据登录返回“验证失败”，未重复尝试或修改密码，需用户登录后核验页面。
尚未完成登录后线上实际操作验收，也没有签发盒子MQTT账号、激活阳江传感器或上传真实数据。
盒子仍只完成本地采集与Wi-Fi/TCP/TLS验证，不得声称已经入库或大屏验收。
旧通用审批入口/其他角色简化仍按SIMPLE_DEVICE_MANAGEMENT.md记录的剩余范围处理。

恢复：安装器失败路径恢复旧源码、关闭简化模式、移走新增drop-in再恢复服务；
本次未触发恢复。若后续手动回退，先停止新写入并评估已创建身份，不能盲目恢复全库覆盖新数据。
前端可从api-before恢复旧index.html；保留新旧哈希资产以免打断已有页面。
