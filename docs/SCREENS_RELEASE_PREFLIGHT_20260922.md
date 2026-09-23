# 独立基地大屏：线上基线只读核对（2026-09-22）

范围：本地 `codex/base-screens-sms` 候选与当前网站、物联网 ECS 的运行文件、服务、数据库迁移及路由对照。仅使用已知 SSH 主机密钥和既有管理通道读文件/状态、读取数据库迁移表，未写服务器、重启服务、发送短信或修改数据库。本报告是后续语义合并的输入，不是发布验收。

## 已核实的线上状态

| 项目 | 本次只读证据 | 结论 |
|---|---|---|
| 网站管理前端 | `/var/www/huahai-iot-admin/dist/api/index.html` SHA256 `d30f17d31ee184bf9fd722e326cbe77120efc6f36c60b224466e69de0c4c16ba`，与原传感器配置工作区当前构建相同 | 网站前端包含比独立大屏分支更新的资料识别工作；不能直接整体替换静态目录 |
| 旧大屏 | `/screen/index.html` 为 `f164e8430e5aad1476ad598e6f3b75d165b12a0455d1436f51ea5c8c63d3004c`；`app.js` 为 `d91c63117e7b7505c9facdf1c3ce1dc96c1fc4be1d6360407b47b8bdc0d17fc5` | 本次尚未切换旧大屏；入口无 Cookie 的 HTTP 检查返回 302，未据此判定密码门禁完整有效 |
| 旧站点目录 API | 无 Cookie 的 `GET https://huahainongke.com/api/iot/v1/stations` 返回 **200** | 在给不同公司开放新大屏前必须关闭该公开数据路径或纳入同等鉴权；新页面自身的权限校验无法替代这一步 |
| 新管理目录 | `GET https://iot-admin.huahainongke.com/api/iot/admin/v1/screens` 返回 **404** | 新管理 API 尚未上线；本地功能不能作为线上可用状态报告 |
| IoT 服务 | `huahai-iot.service`、`huahai-iot-admin.service`、`huahai-channel-worker.service`、`huahai-config-dispatch.service`、`huahai-document-worker.service` 均 running；本机 `127.0.0.1:8080/readyz` 返回 **200** | 服务层正常；不等于新版本部署或真机数据验收 |
| 数据库迁移 | `022_aquaculture_live_configs`、`sensor_cfg_013`～`015` 为 APPLIED；查询无 `screens_000_iam_isolation`、`phone_auth_001` | 线上已含水产和说明书迁移，新大屏/短信迁移未应用。`screens/001` 当前候选没有单独的迁移台账项，不以台账空值单独判断其存在性；新 `/screens` 404、源码及路由共同支持未上线判断 |

IoT ECS `/opt/huahai-iot-platform` 不是 Git 检出。`huahai-iot.service` 和管理服务本次检查时的启动时间分别为 2026-09-22 12:58:06 与 13:22:18 CST；所比较的现有核心源码文件时间早于服务启动。线上版本证据采用实际文件 SHA、服务状态、静态资源、API 路由与迁移记录，不假设某个本地分支 HEAD 就是线上版本。

## 精确代码差异

读取 IoT ECS 两个 Python 包顶层 98 个 `.py` 文件摘要：独立大屏工作区有 79 个相同；原传感器配置工作区当前文件有 94 个相同。后者包含未提交的用户现有修改，不能在原目录直接开发或以 `git show` 代表其当前内容。

独立大屏工作区**缺少**四个线上文件：

- `src/huahai_iot/aquaculture_real_engine.py`
- `src/huahai_iot_admin/aquaculture_real.py`
- `src/huahai_iot_admin/local_manual_fields.py`
- `src/huahai_iot_admin/local_template_mapper.py`

有 13 个线上文件与原传感器配置工作区当前内容完全相同，但与独立大屏工作区不同：`huahai_iot/{api,config,vision_provider}.py`，以及 `huahai_iot_admin/{models,iam_management,production,sensor_documents,sensor_document_api,sensor_document_repository,sensor_document_worker,sensor_catalog_api,sensor_catalog_repository,local_manual_isolation}.py`。其中独立大屏候选对 API、配置、IAM、模型和 production 又有本次合法改动，必须逐文件语义合并，不能用任一侧的整个文件覆盖另一侧。

另两个线上文件 `huahai_iot_admin/{api,postgres_repository}.py` 与本地 `94ea9b6` 提交完全一致，较独立大屏基线 `260457f` 分别多 12 行和 2 行：安装真实水产路由，以及接入 `PostgresAquacultureRealMixin`。线上数据库同时已有 `022_aquaculture_live_configs`。把当前独立大屏的这两个文件直接覆盖上去会移除已在运行的水产能力；整包回退到本地旧基线也会遗漏对应模块和迁移。

## 两层路由及静态文件

网站和 IoT 的管理路由白名单各有 151 条。独立大屏候选有 171 条：其中 24 条为新屏幕/短信入口；另有 3 条把当前网站水产 UUID 的精确匹配写成较宽的通用参数匹配。线上两层还各有 7 条候选缺失的规则：6 条水产专项及 1 条说明书草稿丢弃。不能复制候选白名单覆盖任一服务器；应以线上实际配置为底，加入新路由、保留旧规则和较严格的 UUID 约束，再做两层 `nginx -t` 与无 Cookie 验收。

网站当前管理 vhost SHA256 为 `d7b937ec389a2520ab0881382fa21cc0b2305ed0d315839ab7d3a5cc920ec307`；IoT 私网管理 relay 为 `24056640a96e4bfde1daea2a759c11013d53ee70816ba48f804f618aab6f8738`。部署前需重新取值并备份，因为这些摘要会随其他任务更新。网站与 IoT 管理路由集合虽然都是 151 条，水产路由的参数模式并不完全一致。

本地候选 `admin-web/dist/api/index.html` SHA256 为 `e317730c5de278d3...`，与线上当前 `d30f17d3...` 不同。新前端应在保留当前说明书识别与水产界面的源代码上重新构建，再验收完整导航和权限；本地模拟截图不代表该合并版本已通过浏览器验收。

## 下一阶段应形成的可审查候选

1. 从本次实际线上文件与原传感器工作区的当前修改构造隔离集成基线，保留 `94ea9b6` 的水产路由/模块及 `022` 数据结构；将独立大屏的 IAM、安全修复、屏幕和短信变更逐文件合入。不得整体合并旧分叉或覆盖原脏工作区。
2. 对 98 文件清单逐项记录“保留线上/采纳新变更/语义合并”的决定及新 SHA。以线上当前前端资源为基线构建，保留资料识别和水产能力；重新运行 Python、前端、接口、真实 PostgreSQL 专项测试。
3. 按实际线上 schema，在隔离数据库预演新增 `screens/000`、`screens/001`、`phone_auth/001` 的应用与功能开关。先核对迁移 022 与现有 sensor_cfg 001～015，不重跑既有 seed、旧迁移或历史回填。核查公司账号和独立审批人，不让短信验证自动授予权限。
4. 整合两层精确路由，明确旧 `/screen/` 的受控跳转、`/screen-api/`、`/api/iot/v1/stations`、旧 WebSocket 及别名如何关闭或鉴权。现有公网站点目录 200 是公司隔离的实际旁路，必须与新入口上线同一发布窗口处理。
5. 发布评审时交付目标服务器原文件 SHA、候选 SHA、数据库备份与恢复演练、Nginx 原文备份、静态资源回滚包、服务进程切换方案和全新浏览器会话的甲/乙/平台三身份验收表。回滚程序时保留更严格的 IAM 范围限制，并保持旧公开数据旁路关闭；数据库新增表与审计记录不自动删除。

本次核对没有形成第 1～5 步的集成候选，也没有对生产执行写操作。短信签名、模板、密钥与发送额度未在本次只读核对中验收；真实设备和遥测仍需另做试点。

## 2026-09-23 追加只读复核

集成候选现已在独立工作区固定为 `4957de8`（后续文档记录见 `8f86477`、`db091b4`）。网站管理路由、网站公开 API、旧大屏门禁与静态入口、IoT 管理路由，以及七个本次拟替换的 IoT 核心源码 SHA256 均再次与审查包的预期线上摘要一致；网站和 IoT 管理服务仍在运行。线上 `phone_runtime.py` 不存在，新手机号服务未部署。阿里云模板已通过；一次控制台真实发送记录为成功且用户确认收到，应用发送凭据仍未配置。

生产库只读查询显示 12 个 ACTIVE 基地，当前有效角色分配中 `PLATFORM_SUPER_ADMIN` 为 1 人，未找到 `ORG_ADMIN` 等公司管理角色。用于甲/乙/平台隔离验收的公司账号仍须另行确定与开通；不能用平台账号模拟公司身份。此追加核对未上传包、备份数据库、执行迁移、改路由或重启服务。

用户选择 `yangjiang_field_01` 作为首个试点。只读查询显示它有 1 个登记为 ACTIVE 的网关和 2 个传感器，但该网关 `last_seen_at` 为空、PostgreSQL 近 24 小时观测事件为 0；这不排除 TDengine 等其他路径有数据，也不足以证明设备当前在线。线上 12 个 ACTIVE 基地都属于同一组织，因此甲/乙公司隔离按用户选择，先在隔离测试库构造第二组织与测试账号；生产真实双公司验收须等另一家公司及人员正式开通后进行。

现有匿名站点目录也列出“阳江设备联调点”的 `source_type=DEVICE`，但同时明确 `data_truth=FIELD_UNVERIFIED`、`field_telemetry_verified=false`、无 `last_seen_at`，展示文案为“尚未实机验收”。另一个“阳江海水养殖基地”标为 `TEST_GENERATOR/TEST_ONLY`，两者不能混同。阳江试点因此只能验收页面、配置和权限；真实设备遥测需要单独提供现场实测证据。
