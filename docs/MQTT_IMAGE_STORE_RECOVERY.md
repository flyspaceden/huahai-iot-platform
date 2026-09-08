# MQTT 镜像存储兼容修复与恢复门禁

状态：本地候选，尚未重新部署。旧冻结包与旧备份均不修改。

## 已证实根因

旧批次 `20260908T182446Z-b3ae823a` 的镜像已加载。Docker 29.7.2
containerd store 以 OCI manifest 摘要 `fea15f5a…` 暴露镜像；本地 classic
store 以 config 摘要 `93a0bdfc…` 暴露镜像。旧脚本只查 config 摘要，误判失败。
云端只读证据：`t-gz06wh4piuqv01s` 和 `t-gz06wh55omgieww`。
manifest、config 和三层内容对应同一份已冻结 AMD64 Mosquitto 归档。

保留状态：Paho 2.1.0 和已加载镜像。没有 Broker、MQTT 数据库对象或服务用户。
原 worker/admin 健康，九个受保护源文件校验一致。不是完全恢复至干净环境。

## 本地候选改动

- `mqtt_image_identity.py`：固定归档 SHA，核对 OCI index → manifest → config →
  有序 layers 的摘要关联；只允许两个精确不可变镜像 ID，校验 linux/amd64、
  RootFS 与 manifest Descriptor，不接受可变标签或未知摘要。
- 安装器将已验证的实际 ID 记录在私有批次 ownership 文件中；临时初始化容器、
  Compose 固定 image 行、容器验收均使用该 ID。生成配置在创建容器前逐字复核。
- 安全停止路径只依赖已记录 ID、实际容器 ID 与严格容器属性，不要求归档仍可读取。
- 新依赖进入加载前 root 信任检查和冻结依赖清单。
- 失败记录只写阶段与固定错误码，不保存 SQL、密码或原始子进程输出。

镜像候选测试：四个相关测试文件 83 项通过；加入恢复入口后五个文件共 111 项
通过（锁定项目虚拟环境，含实际离线 pip 安装和文件/字节码核验）。这不是云端验收。

## 恢复入口（本地已实现，待重新冻结与云端预检）

安装器新增显式配对参数 `--recovery-manifest`、`--reviewed-recovery-sha256`。
恢复源码清单 `deploy/mqtt/recovery-20260908-source.json` 对应只读云任务
`t-gz06wh794aigmio`，独立绑定六份旧记录摘要。新冻结依赖还必须包含
`mqtt_step1_recovery.py`。未传恢复参数的普通安装逻辑仍拒绝已有 Paho。
新备份记录恢复清单摘要，apply 时再次比对；不能换一份恢复清单继续执行。

下列门禁已实现：

1. 独立 recovery 入口，不改变普通 clean install 拒绝已有依赖的规则。
2. 独立审核并绑定旧 batch、freeze、backup-state 和失败 journal 摘要；旧状态必须
   是步骤 00 完成、01 开始后失败、代码回退完成，不能存在更后面的安装步骤。
3. 当前服务、原配置、受保护源码、数据库 MQTT 对象、用户、端口均需匹配旧状态。
   只允许已证明的 Paho 2.1.0 和同内容镜像残留。Paho 不仅检查版本，还核对固定
   wheel 对应的安装文件；任何额外差异拒绝。
4. 使用全新唯一批次、全新审核冻结清单和备份，记录旧批次关联，不覆写旧审计目录。
5. 校验并复用这两项已知依赖；不重复未知状态的操作，不盲目重载镜像。
6. 恢复失败的基线包含这两项既有残留，不能宣称恢复成最初无依赖的环境。
7. 负测覆盖旧 SHA 错误、后续步骤存在、额外账号或数据库对象、端口占用、
   Paho 文件篡改、陌生镜像、复用旧批次。

旧 Step1 软件包不包含新身份模块，新候选不能套用旧 freeze SHA 执行。
本轮不升级 Stage A 证书接收器，不开放公网 8883，不传真实 TLS 私钥。
