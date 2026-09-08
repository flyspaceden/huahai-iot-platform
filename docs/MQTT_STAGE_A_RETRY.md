# 证书传输阶段 A：账号备注修复与重试

## 已确认的失败及回退

原部署脚本SHA87a5f4ea5b141c3f58101f704aad132924149aea0d029af832e5fa65f367b4f6使用 `huahai-cert-stage-a:<batch>` 作为账号GECOS备注。冒号不允许出现在passwd该字段，导致useradd失败。

- IoT原apply：t-gz06weeg8qu46ww，Exit1。生产脚本抑制stderr，不能把本地复现错误当成生产原始输出。
- 主任务在无网络、只读临时Linux容器以同参数复现Exit3与invalid comment；修成连字符后，在另一无网络临时容器成功创建系统账号及独立组。
- 回退核验：t-gz06weeo1wqo4cg，journal ROLLED_BACK_PRESERVED、errors为空；专用账号/组、六代码目标、SSH dropin、公钥授权和sudo授权均不存在。
- 原状态复核：t-gz06weevmsdcg74，原只读preflight与失败前一致；SSH、TCP试点、主服务、管理服务active，10011仍原监听，8883未监听。安全组未修改。
- 网站原批次20260908T004631Z已成功的独立SSH机器身份和固定hostkey配置保留，不重新生成机器私钥；旧IoT隔离备份保留。

## 最小修复与验证

`scripts/cert_sync_stage_a.py` 原样纳入版本管理，修复后SHA141254963221b165354756ba28d29506072d9adbd12487f3ba2a59ecfd58e003。只接受规范UTC批次，GECOS用 `huahai-cert-stage-a-<batch>`；标记进入preflight，apply/useradd/journal采用同一冻结值。rollback继续读旧journal标记及UID，不重算，从而保留旧批次回退语义。

主任务独立19项脚本测试和实际隔离账号创建通过；独立只读审查未发现新增P1。新IoT重试必须新批次、新preflight/SHA和同名账号/组ABSENT检查，不复用失败journal、不放宽权限。

## 包成员门禁

此前macOS tar加入了隐藏AppleDouble成员，整体hash和源码hash虽正确，实际成员不止六个，已在上传前拒绝。当前执行继续使用经tarfile实际枚举确认的clean包SHA77e07b8efd46c99f549df75f51684f9a377cde92745b8619fb2daf4ee0abbd97、原manifest SHAd15de84e2b034359fc15d5eb20f95359dc94db3b58a2613ffd932c5f40fabc7f，六源冻结62df9a0。

新增 `build_mqtt_certificate_payload.py` 仅从明确Git提交导出固定六个源文件，显式TarInfo、不继承文件扩展属性，固定时间生成可重复包，再核验实际成员/类型/每文件SHA。6项测试通过。此工具的新产物仅用于后续批次，未替换当前已授权clean包。

## 当前授权边界

主任务已授权仅IoT新批次按修正脚本重新preflight/apply，成功后只允许原已审私网22来源172.17.228.114/32规则及固定命令/转发拒绝验收。没有授权本阶段发送TLS私钥、安装Broker/timer或开放8883；原10011与鱼类业务保留。

本文件记录代码修复和重试授权，不是新批次已成功的声明。最终状态须以实际回执、账号权限、SSH配置及网络验证为准。

## 新批次主机侧回执

新IoT批次20260908T011006Z：t-gz06weff0rrfi0w preflight Exit0（与原值仅批次/安全GECOS标记预期变化）；t-gz06wefgwqzyb5s apply Exit0；t-gz06wefk4g0n94w独立核验Exit0。专用账号UID/GID996/996、独立组、15项SSH有效限制通过，任意sudo id及wrapper额外参数均被拒绝。原SSH/TCP试点/主服务/管理服务active。

当前SG仍为原7条，未提交新规则，私网SSH实际登录尚待规则放行验证。操作界面要求规则动作确认，保持未提交，不用其他通道绕过。TLS receiver配置/证书目录不存在，未发送真实TLS私钥，Broker/timer/8883未启用。以上主机侧成功不等于证书通道或MQTT完整上线。

## 精确内网规则已保存

用户在主任务明确允许网站172.17.228.114到IoT172.17.228.115的内网SSH连接后，部署任务已保存并逐项核验新规则sgr-7xv203r2dglom75baojv：目标组sg-7xvihusl0n3l1e3fyfj7、TCP22/22、来源172.17.228.114/32、优先级1、批次描述20260908T011006Z。原7条ruleID/显示内容保留，共8条，仅此1条增量。回退只能撤销这个新规则ID，不删除原规则/安全组。

当前正在进行网站严格hostkey/专用公钥/固定命令及转发拒绝的实际验证，尚不将网络规则保存等同于受限通道验收。10011/8883/Broker/timer/真实TLS私钥仍未变更。密码本已补专用身份路径、公开指纹和本规则ID，不取回网站机器私钥。

## 阶段 A 最终验收

STAGE_A_VERIFIED，最终IoT只读任务t-gz06wejrqwsub5s Exit0。主任务已读取本地cert-stage-a-acceptance.json，核对批次、脚本SHA、六源commit及准确SG规则ID与授权一致。网站专用公钥认证和固定hostkey均通过；无原始命令空stdin到固定receiver返回预期配置缺失失败（Exit1），原始id命令Exit64且stdout为空；实际direct-tcpip请求Exit255且服务端明确administratively prohibited，不是超时或客户端未请求转发。

原7条SG规则、六源SHA及15项SSH限制、原SSH/sudo配置均通过最终检查；ssh/TCP试点/API/admin正常，10011仍原PID2395770，网站10011配置SHA不变，后台/大屏/武汉水产API HTTP200。尚未传TLS私钥、安装Broker、启用sender/timer或开放8883。后续阶段B必须独立核验镜像guard、证书分发和实际服务，不能把阶段A成功当成MQTT上线。
