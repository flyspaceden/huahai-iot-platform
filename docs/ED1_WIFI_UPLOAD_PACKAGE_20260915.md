# 阳江Wi-Fi上传程序交付记录

## 2026-09-16 实机兼容修正

实机在wifi_runtime.BoundedStream.write报SSLSocket没有settimeout，尚未完成MQTT CONNECT发送。
原因：此前测试替身与CPython TLS对象有该方法，未覆盖MicroPython TLS流接口差异。
核对MicroPython v1.22.0官方extmod/modssl_mbedtls.c，SSLSocket仅提供setblocking，
实际I/O转交其持有的底层socket。修正为保留底层socket，在TLS对象缺少settimeout时
对底层设置超时/非阻塞；CPython仍优先TLS对象，避免操作已被detach的原socket。
不省略超时，不关闭CA或主机名校验。
增加无settimeout的MicroTLS替身、分段收发、超时、QoS1及回执测试，设备相关53项通过。
已同步到outputs/ed1-yangjiang-20260915/wifi_runtime.py，仅需替换该文件，不覆盖专属配置和队列。
尚待用户在盒子上重试；没有重新连接公网占用盒子Client ID，也没有新增云端数据。
参考：https://github.com/micropython/micropython/blob/v1.22.0/extmod/modssl_mbedtls.c

账号由用户在管理后台提交，申请5ff45037-85d1-47b7-8b4a-d6714b4108d6。
已核验DEVICE/ACTIVE/SYNCED，凭据版本1，到期2026-10-16 04:57:17 +08。
现有密码使用RSA-OAEP加密导出，在本机解密，仅写入用户指定密码本和忽略目录内device_config.py。
没有重复创建/轮换密码，没有把明文密码输出到云助手日志，没有复用admin密码。
账号/Client ID为hh-c8f5e7bf190443c98413997b0fe61874。
已用同一程序的Client/VerifiedContext从电脑登录公网8883并订阅本节点receipts成功；
随后断开，没有发送任何传感器报文，不构成真实上传验收。

新增wifi_runtime.py及本地固定副本hh_mqtt_base.py（MicroPython官方umqtt.simple 1.8.1，
2026-09-15从官方仓库获取，MIT许可保留在UMQTT_LICENSE）。
补充有限超时、分段读写、包长度上限、包编号回绕及QoS1限制，使用已实机验证的SSLContext API。
main.py在有device_config且UPLOAD_ENABLED=True时启动整合流程；缺少配置仍本地采集。
新增STORED_CONFIRMED及实际温度输出，不记录任何密码。每10秒采集，每30秒重发最多4条。
Outbox按实际文件大小读取缓存，避免在MicroPython里预先请求1MiB读取缓冲。

## 线上启用接口补修

后台启用温度时返回409，原因是admin_rpc.transition_sensor仍有旧标定前置检查。
新增MQTT013，只在简化模式开启时跳过此标定前置检查，认证、基地/网关状态、版本、审计、幂等保留。
真实隔离PostgreSQL测试8项通过（含正常角色RPC调用、关闭模式拦截、无标定启用、幂等与审计）。
013实际已应用，2026-09-15 17:16:38 GMT-4，Exit0。
SHA256：0ecf184c63c22f4abaefd8f8b90838ab516211ed150d8abdfea7de3f2b35652b。
旧函数备份：/data/backups/huahai-sensor-transition-013-20260915/transition-before.sql。
随后正式后台确认yj-ed1-soil-temperature已启用、无标定记录；moisture仍未启用。

## 交付边界

设备侧48项测试通过；源码和专属配置语法检查通过。
包位置outputs/ed1-yangjiang-20260915，包含专属密码，整个outputs目录被Git忽略。
用户只需修改Wi-Fi两项，备份设备后上传所有.py和CA，main.py最后上传。
尚未验证整合程序在ED1上持续运行、Flash断电恢复及首次STORED/后台/大屏一致性。
湿度单位、负温度仍待核验；不上传湿度，不执行投喂/继电器。
普通NTP校时不是认证时间源，当前为联调方案。证书ACME续期连接问题仍未解决。
