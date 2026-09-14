# 证书维护定时任务部署记录

## 已完成

- 网站ECS（172.17.228.114）安装并启用 huahai-mqtt-certificate-sync.timer。
- IoT ECS（172.17.228.115）安装并启用 huahai-mqtt-certificate-check.timer。
- 两端首次systemd运行返回VERIFIED，实际证书指纹一致：
  231c9f4fb746698492880154fe1707cd8adcf6df0643b80c49bc73de006fec0e。
- 网站现有Certbot续期计划保留；新增仅匹配iot-admin域名谱系的deploy hook，原有两个Nginx hook未修改。
- 网站每小时补偿同步，IoT每小时独立检查；故障记录authpriv日志，未配置短信/邮件告警。
- 未新增SSH账号或密钥，继续使用既有固定接收通道。服务器私钥未发送给硬件，也未进入代码包或日志。

部署包：mqtt-certificate-timers-20260914-v2.tar.gz，5132字节。
SHA256：9fbb61ab98b6d003d1151a15314280aa458d48461023113fb11f925897269112。
IoT只读预检 t-gz06x36bdm5jyf4，发送 f-gz06x36wk9213wg，安装 t-gz06x3721b9nmdc（19:48:38 GMT-4，Exit0）。
网站通过已授权SSH安装，Exit0。两端记录分别位于：
/data/backups/huahai-mqtt-cert-timers-20260914-website/verified.json 与对应 -iot/verified.json。
本地发送和健康检查回归26项通过。

## 续期演练与限制

正式证书有效期至2026-12-03 01:08:40 UTC，未替换。
服务器Certbot1.22.0不支持--run-deploy-hooks，首次命令在参数解析处退出，未执行续期。
随后使用支持的renew --dry-run命令，测试签发服务出现HTTPS读取超时，演练未通过。
5秒连接诊断对测试和正式ACME目录均超时；已继续进行更充分的连接时限诊断。
不得把同步/检查成功等同于未来实际签发必定成功。

后续诊断：将连接时限提高到20秒后，测试ACME仍在TCP阶段超时，正式ACME一次TCP已连接但TLS未完成；
强制TLS1.2的只读诊断也超时。本机访问正式ACME目录HTTP200。
这将问题范围缩小到ECS的签发服务连接路径，尚不能认定是哪一个防火墙或网络运营方造成。
未修改DNS、出站代理、CA签发机构或现有正式证书。
公网若先用于TLS联网测试，必须向用户说明续期演练尚未通过并另行取得明确开放确认；DEVICE保持关闭。

## 公网准备检查

网站安全组sg-7xvh09xro073vdq2iy36关联该网站ECS，当前11条入方向规则，无8883。
主机firewalld运行，现有开放端口无8883；Nginx支持stream，尚无8883监听。
原有宽端口规则与本任务无关，未修改。
后续公网变更必须明确确认：网站TCP8883代理到IoT172.17.228.115:8883，
仅增补对应安全组和主机防火墙规则，保留TLS/身份认证，不开放数据库与明文1883。
4G来源IP可能变化，若开放0.0.0.0/0会允许互联网连接尝试，必须靠TLS、凭证、主题ACL和限流控制接入。
