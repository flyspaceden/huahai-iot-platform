# 2026-09-21 说明书识别发布记录

## 2026-09-22 连通性与部署通道实际进展

- 用户批准受限出口后，网站 `huahai-doc-egress.service` 已运行；仅 IoT 私网源172.17.228.115可接入18890，未新增公网来源。云助手 `t-gz06xsrv31ex6o0` 的完整回执：百炼无密钥请求401、依赖镜像200、非白名单网站CONNECT403。端到端TLS未关闭。
- 本机显式使用现有爱买买部署密钥后，网站SSH已通过；原先未指定该密钥导致的认证失败不能等同于无可用SSH。
- 原私网受限部署账号只有channel-health与两项旧MQTT操作。`channel-health` 实际SSH返回COMPLETED/CHANNEL_READY，未执行旧修复。
- 用户明确批准长期专用部署管理权限。新账号 `huahai-ops` 使用独立Ed25519密钥，私钥仅保存在网站 `/etc/huahai-ops-ssh/id_ed25519`。来源限172.17.228.114/32，密码/交互认证、TTY、转发及用户RC关闭；保留root sudo部署权限。此账号是管理级身份，不是旧固定命令身份，需保护网站root及该私钥。
- 安装脚本SHA256 `b3d8d0059badcf535257395a1f54c26be458d0343792d808a0d612e566a2d9fa`；预检 `t-gz06xsx58oy4xs0`，应用 `t-gz06xsxba251pfk`，均Exit0。原root/部署/证书账号有效SSH配置比较不变。备份及已安装摘要位于IoT `/var/backups/huahai-ops-20260922`。
- 实际网站→IoT SSH返回huahai-ops，sudo返回root，hostname匹配IoT，两项API/admin服务active。没有修改原账号密码、原证书通道或安全组端口。
- 以下9月21日记录为历史检查点；上述连通成功不代表说明书运行代码、迁移、API密钥及真实识别已经部署验收。

## 2026-09-22 SSH部署实际结果

- PDF八项依赖按锁文件安装成功，pip check无冲突，Argon2密码哈希/验证回归通过。原cffi1.17.1和pycparser2.22安装包及全依赖清单保存到 `/data/backups/huahai-pdf-dependencies-20260922`，本次升级到cffi2.1.1/pycparser3.0以匹配PDF依赖。
- 原001–012再次逐项校验后，仅追加013–015，返回APPLIED。数据库认证备份 `/data/backups/huahai-document-db-20260922/huahai_iot-authenticated.dump`，115527029字节，SHA256 `b7685c8998bab330130bdc212f5c1b233b8b1f6cdc64d6c1b013622333478ca0`；pg_restore --list验证通过。初次未携带认证的备份失败并保留空文件，未触发迁移；认证后重试成功。
- 13项运行代码已按manifest619efe…应用，备份 `/data/backups/huahai-documents-20260921`。
- 两端仅更新admin路由映射：IoT目标摘要 `1cde14a7c1d6252b6129e5ebe70c93d0d22fc3d739d54a0bebfee6a087539d03`，网站目标摘要 `b233f424529d42ab7db51b2aceea7a5a127500b3fe9792333f110b27360fd8fa`。网站需显式 `--nginx /www/server/nginx/sbin/nginx`；默认/usr/sbin/nginx不存在的首次尝试未修改原映射。两端均APPLIED。
- 后台静态文件已应用，index SHA256 `d30f17d31ee184bf9fd722e326cbe77120efc6f36c60b224466e69de0c4c16ba`，保留旧assets和备份 `/var/backups/huahai-iot-admin-static/documents-20260921`。
- 百炼密钥已通过两段SSH的标准输入加密传输，不进命令参数/云助手历史；目标 `/var/lib/huahai-sensor-config/document/bailian.key`，huahai-document-worker所有、0400。此路径记录不包含密钥内容。
- 专用worker与admin使用一致的北京百炼qwen3.8-flash配置，worker经受限HTTPS代理出站；以worker身份GET models实际返回成功并确认模型存在，未做生成调用。
- API/admin/document-worker均active/running，ExecMainStatus=0、NRestarts=0；服务器隔离子进程DOCX真实解析通过且未调用模型。
- 待验收：后台当前登录页，已请用户登录；真实模型生成调用、管理员页面编辑/审核流程及盒子配置应用仍不能据此标记完成。未修改旧盒子固件。
- 用户原始LD764C EC说明书服务器隔离解析实测：9页、4785字符、无不可读页、未截断、识别到Modbus正文；没有调用模型。DOCX与PDF的这些检查是解析器直接验收，不替代浏览器上传/审核流程验收。
- 后台公共入口HTTP200；大屏入口HTTP302，保留原有访问控制，不将重定向认作故障或绕过登录。

### 专用SSH的管理边界

网站登录继续使用本机既有爱买买部署密钥；第二段通过网站 `/etc/huahai-ops-ssh/ssh_config` 的 `huahai-iot-ops` 别名，严格核验原有主机公钥。已实际通过SCP传输依赖锁文件及说明书，传输后SHA校验通过。
该新账号具备root sudo，因此网站root被攻破可能影响IoT。私网source限制与禁转发不等价于限制管理员sudo能力；只应交给授权运维。现有系统SSH/sudo认证日志保留，但不宣称已实现完整终端录屏或每条命令的不可篡改审计。
撤销时应先停用 `/etc/ssh/authorized_keys/huahai-ops` 中本批公钥授权并撤销 `/etc/sudoers.d/huahai-ops`，验证sshd/visudo后reload，再处理该账号现有会话；保留配置及备份供审计。不要修改原huahai-deploy或证书账号。密钥删除/账号清理另经明确授权进行。

## 2026-09-22 已登录网页验收

- admin登录后，在阳江设备联调点的“传感器型号模板”上传用户LD764C EC PDF，返回201；资料ID `31c29308-a60a-45e2-b042-cc8ccad54341`，原文保留。
- 首次网页parse返回422。只读诊断确认PDF隔离解析及服务用户权限均正常，实际错误为 `DUPLICATE_UNRESOLVED_ISSUE`：同份说明书多个表格重复产生相同待核对提示，TemplateDraftInput拒绝。
- 修复仅在组装本地草稿时按原顺序去重问题项，不隐藏不同问题、不放宽发布校验。新增回归后本地service+mapper共21项通过。线上单文件CAS更新 `sensor_document_repository.py`：f295ce… → `b74848cdb7b2e58e3390570786877d53be556d80dcbc90b1a72b46c371b5e256`；原文件保存在 `/data/backups/huahai-local-parse-fix-20260922`。原13文件发布manifest记录历史候选，本次热修复另以此条为准。
- 原网页按钮重试成功，显示9页、8表格；打开草稿可见通信参数、寄存器相关原文及来源位置。型号改为“LD764C（说明书联调草稿）”，添加明确未发布的验收说明，保存成功版本2；关闭后刷新列表可见新名称，证明持久化成功。
- 未确认任何未核验硬件事实。报文CRC不一致、缺少完整字段等5项问题保留；发布按钮禁用，未发布模板或盒子配置。旧UI-SMOKE草稿未修改。
- 已请求用户批准这份说明书1次百炼补充整理实测（4096输出tokens上限，失败不自动重试）。截至此记录尚未点击付费整理，真实模型生成与真机配置应用仍待验收。

## 2026-09-22 单次百炼实测回执

- 用户明确确认后，仅点击一次LD764C的补充整理。任务 `3559e272-54ee-4463-88e9-97e392a738bf`，SUCCEEDED、attempts=1、provider `BAILIAN_QWEN_VISION_V1`、model `qwen3.8-flash`，无error_code。未重试。
- 本次PDF所有页面都有文字，因此验证的是PDF文字→百炼整理，不是照片视觉识别。未据此宣称真实图片输入已经验收。
- 后台“打开候选草稿核对”通过既有幂等键创建独立待审核草稿，显示版本1。旧“LD764C（说明书联调草稿）”版本2未覆盖；job的draft_id为空是现有按需创建草稿路径，模型结果已保存在job.draft_payload。
- 结果包含功能码03、零基地址0、单寄存器等候选；模型选择了土壤电导率及单位转换，同时保留量程、INT16范围、介质和单位等疑点。主审未接受这些为设备事实。界面发布确认及发布按钮禁用，未执行任何模板发布或硬件写入。
- 服务商实际费用本次未查询，不推算为免费。照片识别与真机配置接收/生效仍需各自实测。

## 图片输入验收进展

- 用户授权后续同类少量识别测试直接执行。原手机照片临时路径已失效，改用用户EC说明书PDF第6页渲染的PNG测试图片通路，已明确这不等于手机拍照质量验收。
- 图片资料 `8ead8063-316f-407d-9ad9-575f48635d13`。首个任务 `01ed5ca1-c402-4a8b-b7a8-994e461de9d4` 调用百炼1次；模型返回后的数据库完成接口报EXTRACTION_DRAFT_INVALID。后台最终显示AI_PROVIDER_RESULT_UNCERTAIN，无自动重试，可能已产生费用。
- 根因：Pydantic允许candidate=None且有待核对问题，序列化为JSON null；SQL可选candidate要求省略字段，误将JSON null判为非object。worker完成接口改为省略空candidate，同时保留问题及来源。单页/批量两条路径都补回归，11项测试通过。
- 线上worker单文件CAS从51606c…更新为 `eb03f048952e7345b0aee58c8648c8bc07886a295c6d2433204c54a027479eed`；备份 `/data/backups/huahai-image-worker-fix-20260922`，只重启document-worker且active。未改数据库规则或允许不完整草稿发布。
- 已在明确根因并修复后提交1次针对性图片复测，结果待核验；不得把第一次不确定任务改记为成功。
- 复测任务 `f448ff5d-68bf-442e-93d1-ac4af562600e` 实际SUCCEEDED、attempts=1、BAILIAN_QWEN_VISION_V1/qwen3.8-flash、error为空。两次图片尝试分别保留FAILED与SUCCEEDED，不掩盖首次错误。
- 网页成功打开独立图片候选版本1，原文图片可查看，候选不完整时发布按钮禁用。图片输入→模型→结果入库→后台草稿通路通过，但这不是手机实拍质量或自动配置准确率验收。
- 主审发现模型无依据提及EC-100（该页无型号），并把平台指标编码与有符号/无符号数值类型混淆；不接受这些模型解释为设备事实。正在草稿补充中文人工复核警示，保留原始模型疑点，不发布设备配置。
- 图片候选已补中文人工复核警示和来源说明，并改名“LD764C（图片识别待核对）”；网页确认保存版本2，未发布。没有把模型杜撰型号或指标推断写成已验证配置。接下来实体盒子的V2首次安装、签名配置、配置下发/ACK/采样及断电恢复仍需现场设备配合；旧手机照片清晰度测试需重新提供照片。

本文件只记录实际证据，不把上传/预检当作部署完成。

## 已完成

- 用户重新登录阿里云后，命令 `t-gz06xsj8pa3v6yo` 在两台原有ECS上只读成功。
- IoT：`i-7xvg1vup3yrr8lq2nzoc`（172.17.228.115），API/admin/ingest 正常；document worker未运行、env与百炼密钥未配置；Python3.12.14，PDF依赖未安装。
- 网站：`i-7xvhp6ssraqu3rjkmo8s`，静态index摘要 `4596a53feef9f273254facc755fcb17f135b8693d4e5ad99cad15a896e7bbb09`。
- 13个分片均送达两台服务器 `/data/releases/huahai-doc-1da3b7ac-part001..013`，root0600，未覆盖已有文件。
- `t-gz06xslcl6akkqo` 已验证整包SHA256 `1da3b7ac2ac9c6b2b93f076090b86f9e4ecadc590e884c13a08185a535cf66bc`，两机均仅暂存39文件到 `/data/releases/huahai-documents-20260921`。
- 两机已有 `/data/releases/reviewed-runtime-documents-20260921.json`；SHA256 `619efe16842532f24799ad08cf00a0f47b696f1e951d26f83f66e1ffd66da5b3`，8个既有源码摘要均匹配本地已知历史，5个新模块线上不存在。
- IoT已有pip25.0.1、psycopg3.3.4；cryptography和charset-normalizer未安装。默认dbname=huahai_iot的本机psql探测返回1，尚未确认实际数据库名，不据此执行迁移。
- admin EnvironmentFile：`/etc/huahai-iot-admin/admin.env`及feature.env；API使用 `/opt/huahai-iot-platform/deploy/.env`及feature.env。不输出凭据。

## 待完成

1. 只读核对实际数据库及依赖安装计划，备份。
2. 安装PDF依赖；001–012验证后增量应用013–015。
3. 按已核对manifest安装13文件源码，服务就绪验证；不修改旧盒子程序。
4. 两端Nginx只增加parse/discard白名单，更新后台静态资源。
5. 安全配置百炼Key及worker，真实识别、后台有会话验收；真机另按设备状态确认。

尚未替换运行代码、执行数据库迁移或启用付费识别。

## 网络前置条件（需要用户决定）

- `t-gz06xsm01t51s74`：官方PyPI依赖计划100秒超时，无安装动作。
- `t-gz06xsmupq63j7k`：IoT的DNS能解析百炼，但外网TCP/镜像源超时；网站服务器可访问阿里云PyPI镜像（HTTP200）。
- `t-gz06xsndnhrx1q8`：IoT直连百炼443超时（HTTP000）；网站同一URL返回HTTP401（未携带Key，证明HTTPS路径可达，不是Key失效）。
- 同次只读确认PostgreSQL在容器 `huahai-iot-postgres-1`，数据库 `huahai_iot`、owner `huahai_owner`；原001–012迁移均APPLIED，摘要与审核清单一致。通过现有保护文件在内存使用owner密码，未输出凭据。
- 后续必须先确定联网方案。建议仅供IoT使用、限定百炼及依赖域名、端到端TLS的现有网站服务器出口；该持久网络能力未建立，需要明确确认。不新增NAT/EIP或公网代理。
- 本批仅上传校验过的暂存文件及只读检查；运行代码、数据库和旧设备采集未变。没有配置真实APIKey，没有付费模型调用。
- 本地已有新版网站静态与路由安装器（release/documents-20260921），尚未执行。依赖哈希来自官方PyPI JSON，锁文件1335字节，SHA256 `f75944bf10f89a443c21bd56cff7308d16754e99b76279683ba8bb89575b1f26`。
