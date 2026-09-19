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

## 源码已切换

- `f-gz06xkm1bkttnnk`：发布工具包上传完成。
- `t-gz06xkmhzpe3vuo`：线上预演DRY_RUN_READY，38项摘要/当前版本与服务前置条件通过。
- `t-gz06xkn15c2x340`（17:08:21 EDT）退出0，耗时5秒：38个源码文件APPLIED，备份在`/data/backups/huahai-sensor-runtime-bc1779a`；原活动服务及timer恢复，readyz通过。
- 本步骤未开启新功能flag或启动新sidecar，未修改设备密码或下发设备配置。后台静态界面和Nginx尚待发布。

## 新服务已启动，功能入口尚未开启

- `t-gz06xknmso6gdfk`（17:15:02 EDT）退出0：安装4个unit及control/channel-worker专用env；没有document-worker.env、没有模型调用；设备签名keys目录为空。
- 服务配置器经主代理审查修正并通过11项测试，提交`2ae2a37`。没有修改旧凭据或原服务env。
- `t-gz06xknzyvxzv9c`（17:19:09 EDT）退出0：config-dispatch、config-download、channel-worker三个服务active/running，未经认证下载返回401；尚未设置开机enabled。
- `t-gz06xkos830ga9s`（17:27:55 EDT）退出0：上述3个新服务及API/admin/MQTT ingest均active、NRestarts=0；自21:19 UTC起error级日志计数均0，API readyz=200。此证据不等于设备配置下发/真实设备验收。
- `t-gz06xkoybq21ds0`退出0：IoT公共数据代理`/etc/nginx/conf.d/huahai-iot-private-relay.conf`摘要`5263c470ac2054cbb4741592817842cef0c793f52a9f7038ad625ed8b1199f61`，station路径仍没有channels分支；尚未修改。

## 前端包暂存（尚未切换）

- 网站路由只读`t-gz06xkp34frajuo`：public API include为`/www/server/panel/vhost/nginx/extension/huahainongke.com/huahai-iot-api.conf`，摘要`97960b7655b898c3d9373f631dac85a60a024a2f7d5020570ba03dd150af8f5d`。
- `t-gz06xkpaawo1tkw`创建网站root0700私有暂存目录`/var/tmp/huahai-sensor-bc1779a-20260919`，不在公开站点目录下。
- admin七分片aa..ag上传成功：`f-gz06xkpf5ztu0ao`、`f-gz06xkpjn8nvchs`、`f-gz06xkpmcrcnrpc`、`f-gz06xkpq2xlbb40`、`f-gz06xkpt47wdwxs`、`f-gz06xkpwdrfvk00`、`f-gz06xkpz25otedc`。
- `t-gz06xkq4uvkdon4`（17:43:04 EDT）退出0，服务器合并并确认完整包147841字节、SHA256 `3c2ce31eb4b8e2002245957c441a09516abddbd5cd92037a5ca71e35fc7bc0ed`，仅含index.html和两个固定哈希资源文件；未发布。
- `t-gz06xkqhzdbfzeo`核对大屏文件：app.js摘要`323f9bc7cef18433b413109d833bbf3d1a4933cc16ed6f689f9083afe36ef886`；client摘要`0eef4b6eef5bd2256cc37f125bf91a2eac384ed5ef1e6a1a1c19cf589d1819bb`；水产shared/entry已与bc1779a一致。index摘要`8205df3c0bc5f5c305ccc495c90a2132d08d0c89c87470f77dd904f6e47dc643`，uid501/gid20，发布时保留原元数据。
- 发布集成分支新增`d20f534`，只更新大屏入口查询版本为20260919-sensor-config以避免缓存旧app.js，保留30秒刷新及水产资源版本；verify-channels通过。云端源码仍是bc1779a，无源码二次切换。
- screen包`225a68960c88222cf4682947e155e61b331e7867671cb7c6850238c079164715`分片已上传：`f-gz06xkqqr51cqgw`、`f-gz06xkqvcdt1bls`，尚未合并或发布。
- 图片识别仍无API凭据，已询问服务商/模型（未要求聊天明文发送密钥）；不影响其他部署。

## 功能开关已启用

- 初次预检`t-gz06xkr2mdxmnls`在实际变更前拒绝：旧ingest drop-in目录是root0700，而工具预设755；没有停服务/开flag。只读`t-gz06xkr6uznt5vk`确认原目录0700、两个旧文件0600，均非符号链接。
- 主代理修正为接受并保留已有700/755两种安全目录模式，新增回归测试，13项通过，提交`09094fc`。没有放宽线上目录权限。
- 工具v2源码SHA256 `944775eebe4e8c91ea018a2b04d8e0fc01d1f03a2c7dc4a012fbaec768818a86`，归档`64b5156c4d114f75c037317bcef881e0586271c99e2d4558279f176ff1b538ea`；`t-gz06xkrjjeowg74`预检DRY_RUN_READY。
- `t-gz06xkrnorvtiio`（18:00:16 EDT）退出0，耗时8秒：独立feature.env和四个drop-in应用成功，原活动API/admin/ingest恢复，8080/8081 readyz通过，provision timer恢复。三个新服务开机enabled。
- 读取三个服务实际MainPID环境，仅输出`HUAI_SENSOR_CONFIG_ENABLED=true`是否存在，均为True；没有输出其他环境/凭据内容。旧env/设备密码不变。
- 静态/Nginx安装器主代理复核后提交`ef5b84c`；后台静态安装测试11项通过，Nginx安装+变换测试19项通过，三个网站工具Python3.6语法解析通过。它们仍须分别线上预检/应用，不能把本地测试当作发布成功。

## 路由与后台页面已发布

- Nginx工具包SHA256 `0f6501c3c3c75cbf21cf8369f4ba36eedcd8d571ccdbe9da6c0f3b2bc16a2084`；IoT预检`t-gz06xksbdjbek1s`，应用`t-gz06xksgya84wlc`（18:09:15 EDT）均成功。备份`/data/backups/huahai-sensor-nginx-20260919-iot`。
- 网站预检`t-gz06xkskbuqqgw0`，应用`t-gz06xksqgaanqio`（18:12:13 EDT）成功，备份`/var/backups/huahai-sensor-nginx-20260919-edge`。两端均通过nginx -t、reload、active检查；只修改固定map、admin vhost、公共API include三个文件，保留认证、ACME及原端口。
- 后台发布`t-gz06xksxec08s1s`（18:14:23 EDT）预检后APPLIED，旧index备份`/var/tmp/huahai-sensor-bc1779a-20260919/admin-backup`；旧assets全部保留。新index SHA256 `4596a53feef9f273254facc755fcb17f135b8693d4e5ad99cad15a896e7bbb09`，公网重新下载HTML/CSS/JS摘要均与候选一致。
- 公网无认证检查：sensor-model-templates、sensor-documents和配置payload均401；未知control路径404；阳江`channels`和旧`latest`均200。此为路由/读取与认证边界证据，不代表实体v2采样验收。
- 当前用户后台页为登录页，已请求登录用于有会话的页面验收；没有读取/打印密码，也没有绕过登录。
- 大屏包校验`t-gz06xkt872rd3i8`（18:17:44 EDT）成功，五个成员完全匹配，仍在私有暂存。大屏清洁无cookie请求返回302，未更改访问保护。

## 大屏已发布；线上验收发现一项待发布修复

- `t-gz06xktl56hs3k0`（18:21:46 EDT）退出0：八个服务active/running、NRestarts=0，自22:00 UTC起匹配ERROR/CRITICAL/Traceback等错误文本计数均0；新3个服务boot=enabled；8080/8081 readyz=200；设备签名key数量仍0，未下发真实设备配置。
- `t-gz06xku50idzbi8`（18:27:58 EDT）退出0：大屏预检DRY_RUN_OK后APPLIED。client→app→index依赖顺序替换三个文件，保留uid/gid/mode、赋新mtime；水产shared/entry及其他文件摘要/元数据未变。备份`/var/tmp/huahai-sensor-bc1779a-20260919/screen-backup`含原文件与metadata.json。
- 用户登录后刷新admin页，已看到“传感器采集配置/传感器型号模板/采集程序升级”和保留的“真实养殖配置”。阳江盒子显示旧版固定程序不自动迁移、目标未配置/尚未回报，旧真实采样时间仍持续更新至22:27 UTC。
- 在现有“ED1隔离联调站”创建一个标明“软件验收样例（勿发布）/UI-SMOKE-20260919-DRAFT”的草稿。POST成功、revision=1，样例010304011800007bc8解码28℃，保留未解决问题，发布按钮disabled。没有发布模板、没有修改阳江配置或发送设备命令。
- 第二次编辑草稿出现422 TEMPLATE_REQUEST_INVALID。根因：API `TemplateDraftUpdateRequest`是输入模型子类，Pydantic的model_validate保留子类，后续evidence合并使用model_dump时把expected_revision带入extra_forbid的基础模型。
- 修复仅一处：`sensor_catalog_repository.py`合并重验证使用已有`draft_payload(desired)`规范化序列化器，剔除API记账字段，保留既有追加式证据。子代理补测试后主代理独立审核，catalog/api/sql/regression共21通过、Ruff通过。发布集成提交`25a80af`，开发树cherry-pick为`9b06a41`。
- **该修复尚未上传/部署**。线上文件SHA256为`16bfe748b136b8754637c7b25056b5da2a93dd3f0733d6c6243d3c0b19bc1d29`，修复后为`800913a52e722f2bc544771b665ad2d1f950476c020502ae4dafcad9b0e22e33`，文件14090字节。下一步只需受控备份/替换该文件、重启admin、readyz检查，再重试隔离草稿PATCH；不要重跑12项迁移或重建账号。

## 当前实际暂停原因（18:41 EDT）

Chrome控制台出现Debugger unattached；同浏览器重取/重新claim、新建恢复标签均失败，原生Chrome窗口接口也超时。未再执行任何云端变更；最后云端变更是已确认成功的大屏发布。已请求保持Chrome开启并恢复浏览器控制连接。无在途云端命令。

水产任务已获知本次新基线并释放独占发布窗口；可继续无冲突本地工作，线上动作须先协调，避免旧整包覆盖传感器路由或待修复文件。

后续还需：部署上述草稿编辑修复并完成线上新增/编辑/同步验收；配置真实视觉服务（已问服务商，未得到答案）；生成/配置实际设备签名与首次安装ED1 V2，再做设备配置回执、上传、冷启动/离线恢复验证。没有Git push/远端CI，没有ED1 V2实机验收；不得宣称整个系统完成。

## 19:43恢复后：草稿编辑修复已部署并重测成功

- 用户要求再次尝试后，浏览器连接恢复。水产任务确认没有在途云端操作，暂避本次单文件和admin重启。
- `f-gz06xl0o252eneo`上传固定源码`/data/releases/sensor_catalog_repository-25a80af.py`，root0600，无覆盖。
- `t-gz06xl0ue0zx8u8`（19:43:09 EDT）退出0、耗时2秒：共享发布锁内核对old/new摘要及精确单行差异，备份到`/data/backups/huahai-template-edit-fix-25a80af-20260919`，原子替换单文件，仅停止/启动admin服务。readyz=200，MQTT ingest MainPID前后完全相同。
- 线上源码SHA256已为`800913a52e722f2bc544771b665ad2d1f950476c020502ae4dafcad9b0e22e33`，对应发布分支`25a80af`（开发树`9b06a41`）。因此前节“该修复未部署”已被本节更新覆盖。
- 在原本失败的编辑窗口重试保存，实际页面显示“草稿已保存，尚未发布。版本2。”，样例仍解码28℃；关闭编辑、刷新模板后，服务器再次返回同一UI-SMOKE验收草稿记录。未发布模板、未发送设备配置、未产生新硬件采样。
- 公网回归：阳江旧latest及新channels均HTTP200。
- 大屏标签单独复核时浏览器工具超时并重置会话，未执行大屏修改；不能把这次标签读取失败称为服务器部署失败或完成大屏视觉复核。最后一次云端变更为已确认成功的草稿修复。

当前剩余：真实视觉服务配置、ED1 V2首次安装/签名配置及实际新增编辑下发/回执/采样验收，以及完整大屏视觉复核。基础云端部署与草稿新增/编辑线上保存已经通过；整个硬件闭环仍未验收。
