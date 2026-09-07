# MQTT 证书分发与更新门禁

2026-09-07。本文区分已实现的只读预检与尚未实现/部署的自动分发，不表示自动续期已打通。

## 已实现并验证

`scripts/validate_mqtt_certificate.py` 提供 `validate_certificate(certificate, private_key, trust_bundle, hostname, min_valid_days=7)` 与命令行四路径/域名参数。只输出叶证书SHA256指纹及到期时间，不复制、安装或启用证书。

固定要求OpenSSL 3；版本检查在读取文件前进行。完整证书链按指定本地可信根验证，禁用默认CApath/CAstore，验证sslserver用途、当前及未来至少7天有效性、准确DNS SAN及公私钥匹配。不能用CN或通配符替代指定域名。可信根由部署端配置，不接收来包中的任意CA作为信任依据。

私钥要求常规文件、非符号链接、0400/0600、最多64KiB，非阻塞读取拒绝FIFO。证书链及根包最多256KiB。OpenSSL无shell调用，私钥仅走stdin，stderr不进入日志，超时失败关闭。Certbot live目录中的私钥符号链接不应直接传给此接口；受限分发应在私有staging中形成独立常规文件再预检。

主任务复测：显式 `/opt/homebrew/bin/openssl` 3.6.3，20 passed。默认本地PATH的Anaconda OpenSSL1.1.1暴露了版本差异，已要求子任务修正并由主任务复测；旧版本现在明确OPENSSL_3_REQUIRED，真实证书测试跳过并标明环境依赖，不伪报链校验成功。测试包括完整中间CA链/缺中间链、错key/host/CA、错误用途、过期/临期、CN-only/wildcard、文件类型和权限及错误输出。

## 尚需实现的传输和更新闭环

1. 网站仅发送 `iot-admin.huahainongke.com` 固定证书谱系，经认证加密通道到固定IoT接收操作，不接受任意路径或shell指令。扩大现有域名私钥到IoT的信任边界须明确记录；设备端只拿CA，不拿服务器私钥。
2. 私有staging完整校验后，写入稳定父目录下 `generations/<内容标识>/`；Docker挂载稳定父目录，通过其中`current`相对链接选择整套证书。不得分别bind mount会被替换的cert/key文件。
3. 固定文件锁、fsync、原子切换current与持久状态。重复投递幂等、默认拒绝降级，崩溃后核对磁盘和实际TLS指纹再收口。
4. 仅向核验身份的固定Mosquitto容器发SIGHUP，随后新建带主机名校验的TLS连接，核对实际叶指纹、期限和认证；不能把发送信号成功等同于更新成功。
5. 失败恢复上一有效generation，再重载和验证；首次安装无旧证书时失败必须保持公网关闭。回退也失败时告警并阻止开放，不关闭TLS验证来绕过。
6. 网站Certbot deploy hook加定时指纹协调/重试，检查网站证书、IoT磁盘、Broker服务指纹和剩余期限。仅deploy hook不够：一次分发失败后未必很快发生下一次续期。

## 公网开放前仍未关闭的条件

受限私钥传输、原子发布、真实容器读取权限、新证书SIGHUP实际生效、失败回退、周期补偿和到期告警未验证前，8883不得当作已可交付入口。另需ED1实测TLS算法/根证书/时钟和MQTT报文协议，不能关闭校验来兼容。

原10011自签试点、现有网站证书renew hook、鱼类54f729e运行功能保持不变。本轮没有读取或复制真实私钥，没有修改云端证书/端口。
