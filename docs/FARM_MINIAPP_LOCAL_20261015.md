# 农户小程序与物联网整合：本地开发候选

后端现有两本地API已受控更新为e069ddf，仅本任务库增063，原UI、合成17指定事实及v9权限前后相等。mini塘图提交29eab3f、样式选择器修复bd19ba6；原生已见生产页新入口，新页数据流程仍待验。mini前一提交bcbe337已完成指定真实会话的公司照片只读、原件预览修复、A塘撤权空态与返回导航、恢复A和观察菜单独立允许/禁止；此前只读rollback为memberv9/A唯一/OBSdeny。旧20db/v5的原生待验属于历史阶段。分层验证与运行状态见[塘图专项](FARM_POND_MAP_RECOGNITION_20261018.md)，不套用旧35路由结论。

本轮只在新工作区开发、建本机测试库和联调。没有部署、推送、上传微信版本、修改设备或连接生产数据库。旧微信数据不迁移，也不登记鱼和饲料的期初量。

## 工作区与设计依据

| 项目 | 本地位置 |
|---|---|
| 物联网后端、后台 | `huahai-iot-platform-farm-20261015`，分支 `codex/farm-integration-20261015` |
| 独立小程序 | `../huahai-iot-miniapp`，同名开发分支 |
| 物联网起点 | 本地候选 `85906c440931a3000874ec7d7bea234d09b00d31`；仓库无 Git remote |
| 原小程序基线 | 新小程序仓库 `878682f`；原 `养鸡ai/农户拍照` 不参与写入 |

此前确认的[需求记录](../../outputs/确权小程序整合/需求确认记录.md)、[表结构设计](../../outputs/确权小程序整合/数据库表结构详细设计.md)、[接口设计](../../outputs/确权小程序整合/接口与数据流详细设计.md)和[页面设计](../../outputs/确权小程序整合/小程序与后台页面详细设计.md)继续作为目标依据。本文件补充本轮新确认与实际实现，不把目标文档当作上线证据。

## 本轮补充确认

- 全部原物联网功能与新农事功能一起纳入权限管理，动作与公司／基地／管理组／塘范围分别控制。
- 原物联网只读人员可以单独取得饲料等农事写权限，传感器等其他功能仍按自身权限执行。
- 平台最高管理员管理全部公司与人员。公司最高负责人只管理本公司；身份按公司显式登记，不根据一个全局角色或公司范围数量猜测。
- 平台最高管理员和本公司现任最高负责人均可指定、撤销最高负责人；允许同公司多位。交接须先指定接任者，再撤最后一位。
- “只看大屏”独立于后台入口。会话恢复和大屏读取可用，后台管理路由和接口均拒绝。
- 各模块单独授予读取权限后，通过受控的基地名称选项进行选择；不需要同时取得完整基地／公司档案读取权。原模块内的归属校验使用相同实际读取能力，不借父级资料权限放大数据可见范围。
- 首次放养完全误填且没有后续生产事实时，撤销后作废该轮，塘恢复无当前轮次，保留照片和全部历史；存在后续事实则保留并标差异。
- 照片按当前公司全部有效位置和时间候选判断归属；不能因触发者只负责 A 塘，就把 A／B 重叠候选错误缩成唯一 A。
- 明确属于同公司 B 塘的照片可自动归 B，不受拍照员工仅负责 A 塘限制；其他生产数据仍按其范围校验。
- **公司内照片共享查看**：本公司成员可看公司全部照片，包括其他塘及未归档照片。上传、更正、撤销仍独立授权，修改他人记录仍遵守已确认的作者／负责人规则。这替代此前“未归档照片仅本人、负责人、照片管理员可看”的口径，不扩大跨公司访问。
- 相册按照片所属基地的当地拍摄日归类；国内基地使用已配置的北京时间。首次能确认基地时冻结时区与拍摄日，后续基地时区设置变化不重算旧照片。离线补传仍使用原拍摄时刻；拍摄时间或基地无法确认时保留“日期未确认”，不能改用上传日或手机日期。
- AUTO 照片后来由可靠的新依据从 A 基地改归正确的 B 基地时，按 B 的当地拍摄日追加日期版本，保留 A 的归属及日期历史；这不同于同一基地单纯修改时区设置。未知基地不猜测，旧图没有冻结依据时仍不自动回填。
- 农事批次在所有入口按塘范围控制。原 IoT 基地批次查看权限不能绕过农事塘范围；旧批次及关联检验的列表、详情和写入口一起校验。
- 每家公司在后台维护自己的公式。公式结果只作参考，不自动改写实际投喂、库存或数量账；计算值、人工校正值及原因分别保留。
- 日龄按每次放养／进栏来源日期计算，当天第 1 天；混塘分别显示来源日龄，不能用原批次一个开始日期覆盖所有补苗来源。离线补传按实际作业日期和基地业务时区计算。

## 代码与数据边界

| 实现 | 入口 |
|---|---|
| PostgreSQL 业务、回执、版本、复核、生产及仓储 | `src/huahai_iot_farm/` |
| 农事表与原批次兼容迁移 | `sql/postgresql/farm/` |
| 原 IAM 功能覆盖、公司最高负责人、不可变授权历史 | `sql/postgresql/permissions/`、`src/huahai_iot_admin/function_permissions.py` |
| 原后台路由权限及只读大屏上下文 | `permission_routes.py`、`permission_context.py`、`function_permissions_api.py` |
| 绑定点位的 IoT 只读投影、原大屏已保存水质事件 | `src/huahai_iot_admin/farm_read.py`、`farm_water_monitor_read.py` |
| 生产工作台、相册、仓储、复核、统一权限管理 | `admin-web/src/FarmWorkspace.tsx`、`PermissionWorkspace.tsx` 等 |
| 微信页面、身份隔离和离线队列 | [小程序说明](../../huahai-iot-miniapp/README.md)及其 `miniprogram/services/` |

新业务与物联网使用同一个 PostgreSQL，复用 `iot.organizations`、`iot.stations`、批次和测点身份，新增 `farm` 业务表。现场人工投喂不写设备执行／预留账，组和塘不创建仓库库存账。

每次业务写入、反向更正和命令回执在同个 Serializable 事务提交。修订、复核、来源解释、批次生命周期、照片归属与库存分录保留历史；实际使用不因来源撤销而消失。账面不足保留现场记录并标差异，不能越公司或引用不合法对象。

混塘保留来源图和各次放养日期，后续死亡、捕捞、存量按塘期统计，不自动摊回来源。缺数量量纲时显示未知及完整性标记，不把已知部分当精确存量。原站点单活动批次限制仅对旧批次保留；农事批次结束、恢复及作废必须有对应生命周期依据。

旧后台批次展示明确标注农事来源，编辑、状态变更和既有取消审批均不能直接改写农事批次。旧匿名站点及检验投影排除农事批次资料；完整批次、来源和塘期从有公司与资源权限校验的农事接口读取。V1 动物／养殖指标在农事基地保留原始观测并标记 `UNIT_CONTEXT_REQUIRED`，不能根据基地随意选取一口塘或一个来源批次；V2 测点通道身份保持独立。

设备遥测只读桥保留测点、网关／通道、配置与绑定版本、单位、采样时间、来源、质量和标定信息。当前读数必须匹配设备已报告配置，历史按有效绑定时间读取。趋势使用有界时间窗内的真实观测分段抽样，不补成现场数据。基地级预警保持基地级范围；不能强行算到某口塘。知识复用已有审核资料及版本，不能当现场分析结果。

原大屏的真实水质联调事件保存于 `iot.water_monitor_commissioning`，与正式 `iot.alerts` 分开。农事 `GET /organizations/{org}/units/{unit}/water-monitor` 和 `/stations/{station}/water-monitor` 只读取最后保存状态，不初始化、不重新评估、不改变原版本。只有具备冻结配置点位依据和事件发生时有效塘绑定的事件进入塘视图，无法证明点位的事件留在基地视图。返回保存时间、`DEVICE / FIELD_UNVERIFIED / COMMISSIONING / ON_REFRESH` 和最多 100 条保留范围；没有数据或未配置不能显示正常，演示数据不混入此接口。

## 权限接口

接口继续使用 `data / trace_id` 包装，后台采用原 IAM Cookie、CSRF、Origin 和身份安全规则；小程序采用微信凭据验证后签发的应用会话。后台不把会话换成丢失原基地范围的农户令牌。

| 接口（前缀 `/api/iot/admin/v1`） | 用途 |
|---|---|
| `GET /function-permissions` | 固定功能动作目录 |
| `GET /organizations/{org}/function-users` | 当前公司可管理人员的分页目录 |
| `GET/PUT /organizations/{org}/users/{user}/function-permissions` | 功能覆盖与大屏／后台使用面 |
| `GET /organizations/{org}/permission-owners` | 本公司最高负责人及历史状态 |
| `PUT /organizations/{org}/permission-owners/{user}` | 有版本、命令编号、原因的任命或撤销 |
| `GET /resource-options/stations?for_permission=...` | 九类现有读取模块的活跃基地名称选项，稳定分页，仅七个必要字段；不返回基地详情、计数或批次 |

农事接口前缀 `/api/iot/farm/v1`，覆盖公司申请、四级结构、批次／塘期、作业记录、仓单／分料、复核、照片、文件整理、点数任务及 IoT 读取。实际字段以 `models.py` 和本地 `/openapi.json` 为准。

后台现有员工须由最高负责人显式纳入农事成员，再分别配置功能和资源范围。`POST /organizations/{org}/members/from-admin` 建立独立 IAM 业务身份；不按姓名、手机号或微信账号自动合并。`GET /organizations/{org}/permission-resources` 为最高负责人提供授权资源名称目录，不附带生产数量。普通 IAM 只读账号不因进入后台而自动取得农事写权限。

动作授权不自动授予资源范围或最高负责人身份。公司最高身份不能由普通功能勾选产生。高风险操作继续执行原身份、安全、独立复核、版本和证据绑定；不能用共享超级管理员代理农户读取。

旧水体／病害模块的管理角色校验已兼容本公司明确单项授权；原需要强认证的入口仍要求有效 MFA 凭据与当前强认证会话。MQTT 申请、审核和可用动作元数据共同执行精确授权，保留原 008／012／014 源策略、DUAL／DIRECT_LOGIN、版本、幂等、独立审核及设备证明。公司健康摘要可按功能授权读取；未知节点接入拒绝属于原平台全局证据，继续保留平台／审计员资格。

大屏专用 `GET /screen-overview/water-monitor`、`/screen-overview/disease-demo` 使用 SCREEN 权限；原后台 GET 仍执行 BACKEND 权限。真实水质大屏保留既有 ON_REFRESH 行为，服务器仅可通过两个固定 RPC 初始化系统默认值和 CAS 保存派生联调状态；不能借此配置用户阈值或设备。农事 `/water-monitor` 读取仍完全不初始化、不评估、不写保存状态。

## 本机运行

专用 PostgreSQL 容器为 `huahai-farm-local-20261015`，仅监听 `127.0.0.1:55461`，数据库名 `huahai_farm_local_20261015`。运行角色不是表所有者，也没有超级用户或 BYPASSRLS 权限。

连接材料、测试账号、TOTP、原件及本地额外依赖均位于忽略的 `.local/farm-dev/`；本地密码本只记录其位置。不要把这些文件提交或用于其他环境。

本工作区已按锁文件建立独立 Python 3.12.14 环境，未向原项目环境安装依赖。重新准备环境与运行：

```sh
uv sync --frozen --extra dev --extra documents --extra mqtt
PYTHONPATH=src .venv/bin/python scripts/farm/run_local.py
PYTHONPATH=src .venv/bin/python scripts/farm/run_local.py --admin
```

第一条是农户本地接口 `127.0.0.1:8941`；第二条是 IAM＋农事组合接口 `127.0.0.1:8942`。`--prepare` 显式安装 schema 与测试目录；有历史手工安装的实例须先登记迁移回执，不能重复执行建表。

后台 `npm run dev:farm` 打开 `http://127.0.0.1:4191/farm-local.html`。原 IAM 联调另用显式本机代理 `VITE_ADMIN_LOCAL_API=http://127.0.0.1:8942` 启动独立 4192 端口；正常代理配置不改变。运行器拒绝其他数据库和地址，本地测试登录不在正常部署中启用。

完整旧遥感测试另使用仓库现有 `deploy/remote-sensing/requirements.lock` 安装科学计算依赖；这些与农事运行依赖分开，不能只凭主锁环境推断全套遥感测试环境齐全。运行器显式安装原 020–026 依赖，再安装功能权限和农事迁移；它不安装旧演示种子，也不替代生产迁移方案。

## 验证与交付边界

本轮包含真实 PostgreSQL、跨端 HTTP、原后台回归、微信原生 WXML／WXSS 编译及多轮独立只读审查。

| 验证层 | 本地证据 |
|---|---|
| 最后全后端回归 | 2417 通过、305 跳过、22 失败（370.96 秒），最后失败节点全部属于已在未修改基线重现的集合，没有新增失败；不是全套绿色。日志 `/tmp/huahai-farm-backend-final-complete.log`。随后仅清理九个 Python 文件的行尾空格，AST 结构核对一致，变化的字符串均为 SQL 换行末空格；最终农事／整合／IAM 160 项专项再通过（294.93 秒），54 个迁移首装与重复准备再通过。日志 `/tmp/huahai-farm-final-targeted.log` |
| 原物联网后端扩大回归 | 首次 2256 通过、305 跳过、23 失败；23 个失败在未修改基线 `85906c4` 全部重现。涉及旧指标数 48／49、Nginx 路由清单、旧 ED1 制品／哈希及 MQTT 测试替身。建立完整独立锁定环境后，MQTT 替身项通过，其余 22 项仍为旧基线问题；本轮不扩大修改。日志 `/tmp/huahai-farm-legacy-backend-final.log`、`/tmp/huahai-farm-baseline-failures.log` |
| 本轮旧批次／元数据／公开投影定向回归 | 32 通过；真实 PostgreSQL 同时检查匿名投影不显示活动农事批次 |
| 新确认的旧入口塘范围 | 10 项定向回归通过，含真实 IAM＋PostgreSQL 的 A／B 塘批次、检验过滤及撤权立即失效；无农事接线时旧入口不展示农事批次 |
| 权限与桥 | 26 项 IAM 服务／真实 PostgreSQL 加 4 项真实 HTTP 共 30 项通过；另有会话桥与查询边界检查。版本不一致返回结构化 422／409，不转成 500 |
| 物联网后台 | 最终 75 文件、541 用例通过；`build:api`、TypeScript 和地图资源校验通过。包含大屏／后台 GET 分离、当前公司权限、九模块受控选择、错误态重试及水质只读区 |
| 小程序 | 首轮本地提交 `2b141da` 后，2026-10-16 完成35路由逐页打开与代表页面320px／390px复查；当轮19组Node脚本通过，其中三组node:test共42例（25生产、14时间绑定、3摘要），66 JS／45 JSON／35路由／41 WXML／42 WXSS检查与原生编译通过。实际放养、更正、领料、照片持久补传、PDF生成下载等证据及未验边界见[逐页验收报告](../../huahai-iot-miniapp/docs/逐页验收报告-20261016.md)。随后新增的照片拍摄日实现和专项证据见下节；以上原生数量不冒充新增版本验收，不称全部功能验收完成 |
| 浏览器操作 | 原 IAM 登录、按项授予基地修改且传感器仍只读、大屏账号拦截、负责人任命／撤销、原范围时间窗保留、IAM 员工显式纳入且初始资源为空均已走真实 HTTP；另验证生产提交／更正／事后复核、照片原件上传预览、PDF 下载及 390px 页面 |
| 离线实际页面处理器 | 断网领料 100→分料 60→重启→投喂 20→退料 10，联网一次同步；回执解析实际版本和分录编号，重复同步不重复记账。另覆盖切公司、切塘和迟到响应 |
| 全新 PostgreSQL 重建 | 最终 54 个迁移首装及重复 `--prepare` 通过，业务记录为 0、无期初导入、运行角色不具备 superuser／BYPASSRLS；一次性容器已清理。包含原水质源依赖和新增权限迁移；可选 MQTT 完整源未安装时 006 明确跳过，不创建替代能力 |
| 公司公式和权限 | 35 项受限表达式／时态来源等纯测试、9 项真实 PostgreSQL／HTTP 专项，共 44 项通过；包括模板完整分页、撤权后原料字段及派生参考值遮罩 |
| 已保存水质预警 | 5 项真实 PostgreSQL／HTTP 专项通过；读前后原状态逐值不变，时态测点绑定、基地／塘及公司／IAM 范围、源表直读拒绝均已验证 |
| 最后权限兼容 | 旧模块 9 项、真实水质与大屏 3 项、公司健康与接入读取 1 项、窄选择及内部范围摘要 5 项定向验证通过；包含多公司 grant／deny、无父档案读权仍可读取已授权模块及旧历史状态语义 |
| MQTT 最新原链兼容 | 另一个完全独立容器按原完整链（包括原演示前置）安装 MQTT 001–014 后，006 重复执行及 3 项真实 SQL／HTTP 通过。原路由 15 项通过。验证独立申请／审核、无父读取权、强认证、跨公司及 DIRECT_LOGIN；`mqtt_identities` 保持 0，未运行 Broker／worker。最终专项完成后已清理辅助容器及私有 DSN，不保留该测试库 |
| 公式真实页面处理器 | 100 计算值、90 人工校正及原因经实际小程序页面处理器提交、回执和历史复读成功；实际养殖数量仍为 5，无 FEED 或库存分录 |

独立审查已修复公司隔离、跨范围照片智能归档、撤销来源的下游事实保留、公开投影泄露、权限授予旁路及前端异步上下文竞态；修复点逐项复查。新增业务、权限和数据库重建的最终结果继续补充在下方。

微信真实登录、微信真机、正式对象存储、真实计数推理提供方、现场设备和生产发布未验收。未配置能力明确报不可用。PDF 本地执行使用持久任务和 HTTP 后台处理，尚不作为生产进程崩溃恢复或独立任务 worker 的验收证据。

本轮仅使用本机代理；生产反代白名单、正常工厂的显式业务装配、微信 AppID／域名和外部提供方属于下一阶段接入与发布工作，不据本地成功声称上线可用。既有部署路由清单检查仍有失败，须在获准准备发布时按最终路由逐一审核，不能整体放开路径。

## 公司公式

后台公司公式页可配置、样例校验、发布版本并保留历史。采用有界 Decimal 表达式，支持四则运算、比较、条件和有限数学函数；不执行代码，不访问网络或任意属性。每个字段声明输入名称、来源、单位、作用范围和精度，字段和表达式均在服务端校验。公式修改与删除同时要求模板发布和公式配置权限，不能通过普通字段编辑旁路。

输入只接受现场手填数值和明确的每次放养日龄／原始尾数／原始重量。按实际发生时间重放 STOCK、SUPPLEMENT、TRANSFER，分塘后补苗不会反向出现在早已分出的塘；混塘分别显示来源。原始数量与供应信息仍校验来源记录当前范围；无法证明来源时标未知，不能以已知部分代替全部。没有生产读取权限的员工可记录自己的现场事实，但不能借公式读取原批次或来源历史。

小程序与后台显示计算值，允许人工校正并填写原因，分别保存计算值、校正值、原因、输入证据及模板版本。历史修改使用原冻结版本；离线保留这些信息，联网后服务端重新校验。参考公式没有隐式连锁依赖，也不自动生成实际投喂或库存分录。

旧模板曾保存的 `remainingFeed = prevRemaining - yesterdayConsumption + todayInbound` 没有实际执行，且与新领用口径不同，因此不迁入新账。实际饲料结余仍来自已确认的领料、分料、投喂和退料；没有预置未经用户给定的物种投喂公式。

## 照片拍摄日（2026-10-16 本地候选）

相册、每塘相册和按日页使用服务端冻结的基地时区及拍摄日分组、筛选。明确拍摄时刻与基地后，使用该基地配置的 IANA 时区换算；同一 UTC 时刻在上海和纽约可落入不同日期。离线补传保留原始拍摄时刻，不使用上传时间或手机当前时区。缺拍摄时间、缺明确基地或旧记录没有冻结依据时，单列“日期未确认”，不自动回填历史。

`farm/021_photo_capture_dates.sql` 新增不可变日期版本与照片当前版本指针。`farm.freeze_photo_capture_date(uuid,text)` 在原照片 Serializable 事务内读取当前内容、明确归属及基地时区，冻结日期依据；运行角色只能调用该窄函数和读取同公司历史，不能直接插入、改写日期版本或移动指针。函数限定 `pg_catalog, pg_temp` 搜索路径并显式读取系统时区目录，避免调用者临时对象遮蔽。

基地时区设置变更、普通备注／类别更正和 GET 不改变已冻结日。显式更正拍摄时间或归属会保留原版本，并按该次明确基地的当前时区生成新依据；命令重放不重复生成版本。仅能从唯一不可变几何证明基地、尚缺塘期的照片也可先确认拍摄日；后来补齐同基地塘期不因时区已改变而移动旧日。

新增接口仍使用公司照片读取权限，不扩大生产范围：

- `GET /organizations/{org}/photos?capture_date=YYYY-MM-DD|UNKNOWN` 先过滤再分页，游标绑定日期等筛选条件；同时返回可选日期和照片所属塘名称。
- `GET /organizations/{org}/photos/{photo}/capture-date-history` 返回原拍摄时刻、基地时区、拍摄日及依据版本。未确认日期不能以登记时间补齐。

021 初版时，已冻结 AUTO 照片从基地 A 自动改归基地 B 的日期规则尚待确认，因此当时未将该分支列入通过结论。用户随后明确应按正确 B 基地的当地拍摄日修订并保留历史；现由追加的 022 实现，见下方最终增量记录。旧照片仍不因此自动回填日期。

追加 022 之前，按硬化后的同一 021 SQL／源码一次执行以下专项，**18 通过、0 失败、1 条既有 TestClient／AnyIO 弃用警告（35.30 秒）**：

```sh
PYTHONPATH=src .venv/bin/python -m pytest -q \
  tests/farm/test_photo_capture_dates.py \
  tests/farm/test_photo_date_filters.py \
  tests/farm/test_photo_legacy_regressions.py
```

新增 8 项为 7 项真实 PostgreSQL 与 1 项纯筛选校验，覆盖跨时区／DST、冻结后设置变更、显式修订与重放、未知日期、过滤后分页及游标、旧记录不回填、越界年份回滚、无塘期基地证明及临时时区目录遮蔽。另 10 项原照片／归档断言通过隔离适配器复用，原断言未改，包含隐私与撤销、PDF、原件续传、元数据版本、迟到放养重试、类别与日期筛选、必填附件及双向坐标转换。

这些用例只创建独立 UUID 公司、基地、人员和测试事实，避开 canonical 目录及原生验收公司；适配器的 monkeypatch 在 fixture 结束恢复。没有执行会调用 `seed_local_fixture()`、写入 canonical 目录的原 `tests/farm` 全组，也没有重跑全后端或后台全套；本段不宣称这些全组通过。日志 `.local/farm-dev/photo-final-18-regressions.log` 和隔离范围说明 `.local/farm-dev/photo-regression-scope.md` 均为本地忽略证据。

同一 021 候选还在本机同集群的一次性数据库完成 **55 份迁移首次安装、重复准备跳过 55 份**，业务记录和日期版本均为 0；实测运行角色直接写入被拒、窄函数执行获准。演练数据库已删除并复查不存在。没有在主测试库运行整套 prepare／seed，没有历史回填或期初导入。证据为 `.local/farm-dev/photo-date-fresh.log`、`photo-date-fresh-receipt.json` 和 `photo-date-migration-receipt.json`；主测试库 021 注册仅一行，SQL SHA-256 为 `188be4a619b80e46a3790e7071e42bbe10639aa8152bad00df6ffe1b6a1ca767`，该轮安装的函数正文与 021 源码摘要一致。该历史证据保留，当前函数由下述 022 替换。

另在获准的新 UI 公司通过真实本机 HTTP 新建两张合成 PNG 验收照片，显式修订后分别冻结上海 10 月 16 日、17 日，并回读日期历史及筛选；没有修改原照片、成员权限或生产作业。它们只作为合成界面资料，不是现场拍摄或 EXIF 证据。原生视觉复验由独立页面报告记录；上述后端与处理器证据不代替原生、真机或正式提供方验收。本轮仍未部署、推送、上传、提审或发布。

### 022：可靠 AUTO 跨基地更正

`farm/022_photo_auto_capture_dates.sql` 追加 `CREATE OR REPLACE` 窄函数，不改写已登记的 021，也不新增表、角色或授权。仅当前事务产生的 AUTO 归属、当前可靠基地与旧冻结依据基地不同，才按正确基地的当前时区追加日期版本。相同基地的新几何／塘期重试、该基地的时区设置变化不移动已冻结日期；暂时无可靠基地时保留既有依据，不猜新日期。升级前 NULL 日期指针仍不自动回填，显式时间／归属修订路径继续保留历史。当前公司、有效成员、事务内归属、不可变历史及 `pg_catalog, pg_temp` 防遮蔽检查均保留。

新增 2 项真实 PostgreSQL／API 反例通过几何版本、补苗引发的生产自动重试和几何自动归档触发 A→B。覆盖上海 10 月 16 日改为纽约 10 月 15 日、原归属与日期留存、同命令重放、B 改时区后再次产生同基地新几何仍保留原 B 日期、未知基地不猜及旧 NULL 记录经过同一真实重试仍不回填。没有改写 canonical 或原生 UI 公司资料。

最终候选统一执行原 18 项加新增 2 项，**20 通过、0 失败、1 条既有 TestClient／AnyIO 弃用警告（58.80 秒）**，日志 `.local/farm-dev/photo-final-20-regressions.log`；在上方命令追加 `tests/farm/test_photo_auto_capture_dates.py` 即为该定向范围。没有重跑会 seed canonical 的原 `tests/farm` 全组、全后端或后台全套。

当前链在另一次性数据库完成 **56 份迁移首装／重复跳过 56 份**，业务与日期记录均为 0，运行角色直写拒绝且窄函数可执行；一次性库已删除。新证据为 `.local/farm-dev/photo-auto-date-fresh.log`、`photo-auto-date-fresh-receipt.json` 及 `photo-auto-date-migration-receipt.json`，前述 55 迁移日志未覆盖。022 在主测试库只登记一行，SQL SHA-256 为 `7014bc0004c384abc84e5a3001a69b720438aaef2a7680656093d616f83d56b8`；当前已安装函数与 022 正文一致。

本轮后台日期调用方另有 **23 项定向测试及 `build:api` 通过**。主流程在真实本机浏览器从 4191 连接 8941，以普通成员进入专用 UI 公司：列表显示冻结日期／时区，选择未知日期只返回 3 张旧未知照片；通过真实键盘选择 2026-10-17 后只返回 1 张，详情显示冻结上海 17 日及两版日期依据；切到另一现有本地公司后日期清空、旧详情消失。该次只读联调没有照片、生产或权限业务写入；不把此前后台 541 项结果当作本轮重新执行的结论。

本轮仍为本地候选。自动跨基地规则已由用户确认；原生视觉未完成项、滚轮极值、微信真机／真实身份、现场设备及外部 AI 提供方继续分别待验，不能由这 20 项后端结果代替。

## 小程序续验：同步状态与过期会话恢复

本轮小程序追加两个本地修复：`ebe4ef0` 用限定账号、公司和代际的队列订阅更新可见同步页，自动同步结束后显示当前状态及重试入口；`0b7470d` 在当前认证请求收到 401 后清除认证指针，经单一回调重新打开单页登录。原代际响应先被丢弃，不注销新身份；403、断网及没有旧身份的普通登录失败保持各自行为。认证清除不删除任何按用户／公司保存的原命令、attempted、UUID、缓存或本机文件路径；同账号公司重登后继续使用原回执和原命令，不新建业务事实。两项均已独立只读审查闭合。

最终同一小程序候选的 **21 个现有脚本入口与 `check` 全部通过**。其中四组 `node:test` 为 **47 个用例（26 生产页面＋14 时间绑定＋3 领料摘要＋4 队列订阅），0 失败**；不能将脚本数与用例数相加。检查覆盖 67 JS、45 JSON、35 路由、事件绑定和 41 WXML／43 WXSS 原生编译。证据保存在小程序根目录 `.local/page-audit/auth-recovery-final-tests.log`、`auth-recovery-final-check.log`。处理器及 API／Session 失败恢复测试采用内存平台回调，不等同于真实原生视觉或微信真机验证。本轮没有重跑 PostgreSQL、全后端或后台日期调用方的 23 项；前述各自候选的结果继续保留。

真实微信开发者工具完整重启后，曾记录到 320px 登录过期画面；新源可读到登录入口，并在工具中实际点击“测试农户”、选择原专用 UI 公司成功。随后坐标操作持续返回 `noWindowsAvailable`，截图与页面结构反复不一致，不能可靠扩大实际点击结论。同步页仅从页面结构读到 9 条本机记录。本轮编译及 `App.onShow` 的正常自动同步确曾重试原 AI 命令：原 503 后，旧版处理收到 401，曾将其状态记为 `NEEDS_ATTENTION`，最终保留该状态。没有服务端成功的新 AI 任务，也没有生产或库存事实；人员未手工更改、删除或重建原队列命令。

上述暂停时新主题390px为28／35路由，余7页没有计入。用户随后明确授权AppleScript辅助激活并用原生“居中显示所有窗口”重绘；主流程核对当前路由、结构与新截图，**文案精简前已补齐35／35路由的新UI画面观察，不代表35页全部功能验收完成。** 该阶段实际看到AI／PDF空提交拦截、PDF选择取消恢复、单元相册异常筛选空态、同步原9条及旧AI原命令展开、IoT缺测试通道与读取失败说明；未手工重试、删除或重建旧AI命令。照片详情新增可访问预览按钮，重新编译后390px原图1／1蒙层已实际打开；已有成功PDF任务与下载入口可进入，系统阅读器真正打开尚未确认。

用户进一步授权AppleScript调用原生Quartz鼠标／滚轮后，实际关闭原图蒙层并返回详情，320px照片详情的原始记录展开及内容／归属历史可读；公司日相册16日→17日→未知3张→全部5张、单元筛选2张→全部5张及相应详情／返回已有操作证据。这些发生在文案精简前，不沿用为新SHA全流程通过。用户最新明确不要iPhone 5，后续固定iPhone 15 Pro Max、430px，不再切回320px继续验收，也不宣称全320px通过。

小程序本地提交`4610a08`补预览可访问入口，`7687992`精简35页文案与选择器语义，`e886741`复用首页基地时间显示。三位Agent交叉审查的两处Low／可用性问题已闭合，无剩余High／Medium。上一阶段430px的7路由指定状态包括工作台15:03／基地北京时间、资料整理0文件／空提交拦截、完成任务、原9条同步往返及照片原图打开／关闭；旧AI原命令和trace一致且未手工重试。这是阶段记录，不再作为本轮最终路由计数。

本轮在`e886741`实际闭合生产日期／时间：原基地16日15:03及完整ISO`2026-10-16T07:03:20.445000+00:00`→换17确认→18取消仍17；分钟03→04确认→05取消仍04；不保存离开重进恢复原16日15:03、`20.445000`秒及`+00:00`偏移，数量500、version 2，未写记录。公司日相册16日／17日各自匹配详情并返回原筛选、UNKNOWN3→ALL5→塘A2→普通2→异常空态→恢复公司ALL5→返回Gallery均已实际完成。随后`3c7740a`仅统一日相册导航标题，原生已复核且独立单行审查无发现，不扩大为全部功能验收。

`3c7740a`当前21组脚本exit 0，四组node:test共47例（26＋14＋3＋4），日志为小程序 `.local/page-audit/resume2-final-tests.log`；check exit 0，67 JS／45 JSON／35路由／41 WXML／43 WXSS，日志 `.local/page-audit/resume2-final-check.log`。当前精简UI35／35注册路由已在固定iPhone 15 Pro Max、430px实际打开观察指定状态；15迁移页逐页截图，单元选择、作业顶部／底部、历史→草鱼追溯并展开编号、单塘→饲料已有回执及100／0／0／100统计、AI空图拦截、监测空通道／参考读取失败及证据展开、知识入口均已看到，另重新打开工作台、公司照片、更正原v2／500、同步原9条和资料0文件→原成功任务。本塘→按日页一号塘2张→17日详情→返回仍一号塘／全部日期→返回本塘已闭合，新导航标题正确；不代表每页全部功能、所有表单提交或真机通过。

本轮收尾移除本任务35个临时编译条件，恢复condition并保留其他字段；GUI普通编译／指定机型／79%／字体16／热重载关闭，tracked工程配置与HEAD逐字节一致、9436无监听，先前main／GPU true恢复证据另保留。截图前缀为小程序 `.local/page-audit/resume2-*`；批次页首张错误裁切不作证据，后续完整复核与展开编号图才用于确认。工具仍偶发不对齐，原生居中重绘可推进，不认定根治；没有新增生产／库存／照片记录，没有手工重试旧AI。

上一轮因输入间歇无响应未完成重进，主流程另用独立本地PG只读事务SELECT核实：`transaction_read_only=on`，原记录version 2、`2026-10-16T07:03:20.445000+00:00`、数量`500.000`、修订数2，随后rollback，收据在小程序 `.local/page-audit/final-record-readonly.json`。该数据库证据与本轮新增的原生未保存重进证据分别成立。PDF按钮已下载新临时文件5642字节且SHA同合成测试PDF，默认WPS只见首页，SDK即时回调不证明自动唤起已完成；随后经Preview原有对话框手动选择该单文件，实际呈现完整四象限1页，截图在小程序 `.local/page-audit/resume2-pdf-manual-preview.png`。该阶段下载及文件可呈现已核实、按钮自动唤起未闭合；10月17日前驱阶段已补直接自动打开WPS证据，见末节。两个阶段均未修改默认处理器或PDF产品代码。没有重跑PG测试、全后端或后台23项，也没有上传、提审、发布、修改生产环境或手工新建生产／库存／照片事实。真实微信／真机、滚轮极值、现场设备及AI提供方继续按环境验收，不因35路由观察一并关闭；详细进度见[小程序本轮报告](../../huahai-iot-miniapp/docs/农业科技界面与照片日相册-20261016.md)。

上述前轮结束时，关键数据首页只有三项已确认规则与430×932静态原型检查。用户随后确认第四项职责／关注分离并授权全部本地开发，当前产品实现及验证如下；原型本身仍是示例，旧`3c7740a`的35／35页面覆盖不套用本次新源码。

## 历史阶段：关键数据首页897f967／b5d4429与小程序9954722

后端新增`overview.py`及组织内`GET /overview`，支持`COMPANY／RESPONSIBLE／FOLLOWING`和基地／组／单元过滤；返回逐模块状态、完整授权集合摘要及单元分页。公司设置为`GET/PUT /overview-settings`，默认41206／41201／41202／41207并从真实数值指标目录选1至12项排序；`GET /responsibility-resources`、`GET/PUT /members/{membership_id}/responsibilities`用于后台分配，`GET/PUT /me/follows`只改本人关注。新增独立动作`members.responsibility_manage`与`overview.configure`，不将职责或关注当作授权。

023新增负责／关注／公司指标设置及不可变配置审计，强制公司RLS，关注另限本人；写入沿用版本与原命令幂等。已应用023的SHA为`f6e553ea1ffa4683421ac44c280c1120e6e11bffa07314ebd61ca63a3624b187`；错误基地归属的真实PG反例仍读到AVAILABLE后，追加024约束最新指针与事件的基地／网关，原023保留。024 SHA为`2d16be07b97cc449785e0896a802f2b5099960719cdcc933ee2654e4cadfc523`，已增量应用本地库。023安装前后business_records同为2169，仅证明迁移未增删；独立UUID公司的PG专项另创建放养／采购／撤销等合成事实，不是测试后全库仍2169，也没有回填旧事实。

后端`test_overview.py`＋`test_overview_postgres.py`首次阶段9项通过（9.19秒，1条既有AnyIO警告），精确提交重跑结果见末段日志；不沿用该耗时作为后续重跑耗时。过滤与VOID复核差异等Medium发现及错误事件归属PG反例已修复并独立复核。独立一次性库58迁移首装、重复跳过58份，业务0、运行角色权限保护检查通过，库已删除；不seed canonical。本轮没有重跑旧全后端或原照片全组。

后台新增公司首页指标配置及负责单元分配；5文件41例、类型检查、API构建通过，既有large chunk警告保留。真实4191→8941专用UI公司中，水温上移保存／重读保持，再恢复默认四项顺序；现场员工A／B两塘负责分配保存、重读仍2选。前端High／Medium及同类残留、后台空／错误回执问题已按红绿回归修复并独立复核，保存结果不明不伪装成功。

小程序首页、生产列表、单元详情与监测入口接入概览及精确资源下钻，不悄悄更改当前作业对象。当前22组脚本通过，新增overview 14例加旧四组47例，共61个node:test用例；check69 JS／46 JSON／35路由／42 WXML／44 WXSS。组件tag selector警告已改显式class并独立复核，重新编译后该条消失；5条既有GUI warning保留，旧AX错误计数不当作当前错误。

当前原生iPhone 15 Pro Max、430px已实际看到新首页首屏，公司→负责A／B2个，关注编辑器5授权单元→C保存后只1个C；C卡进入C单塘再返回仍FOLLOWING／C1，当前作业A未变。生产列表卡片和“我负责”标记可见，B预警进入明确B塘监测，先预警后读数，NO_DATA／参考读取失败不伪装正常；返回列表和首页仍FOLLOWING，普通编译重开也保留该选择。后台普通成员四指标checkbox禁用、无保存入口，职责区无数据／保存入口。995的C空相册名称有红绿回归及独立复核，并经临时入口单页实际确认“三号塘”／暂无照片；前面旧标签版首页照片入口的正确路由另计，不将超时点击算通过。一号塘最近作业标题已实际截图。工具仍偶发不同步，不称全部原生状态或真机通过。

代码已本地提交，精确SHA重新回归均exit 0：小程序 `.local/page-audit/overview-9954722-tests.log`、`overview-9954722-check.log`；后端 `.local/farm-dev/overview-b5d4429-tests.log`及`overview-b5d4429-admin-tests.log`、`overview-b5d4429-admin-types.log`、`overview-b5d4429-admin-build.log`。旧release测试曾因标题静态断言未同步失败，修正断言后使用995日志作为最终结果。本轮UI专用公司有指标／职责／关注及审计写入，未改权限，未新增生产／库存／照片事实；独立PG测试事实另计，不能全局称0写入。没有push、上线、生产迁移或原系统变更，AppID保持用户指定值。指定原生流程与收尾见[小程序首页实现报告](../../huahai-iot-miniapp/docs/关键数据首页本地实现与验证-20261016.md)。

后端精确提交最新9项通过、1条既有警告、12.05秒；后台5文件41例、类型及API构建exit 0。本轮唯一临时编译条目已移除，condition恢复且其他配置保留，tracked工程配置逐字节HEAD、9436无监听；普通编译再次见FOLLOWING，最后手动切COMPANY，终态工作台截图`overview-9954722-final-home.png`。PG只读收据`.local/farm-dev/overview-ui-readonly.json`确认UI原记录v2／`2026-10-16T07:03:20.445000+00:00`／2修订、照片5、职责v1[A,B]、关注v1[C]、指标v2默认四序；这不是全库没变化的证明。

## 历史阶段：c507458／332b096

该阶段完成58项用途的初次对照，补库存反向不足、来源绑定、摘要权限、照片失权清理、模板分组及平台共享模板，并形成025～028候选。当时四增量仅在一次性库演练，天气仍为未接入框架；这些是历史状态，后续确认和日常本机增量见下一节。

## 历史本地收尾：f01ada0／aeda9e2／0ddfcfa

产品源为后端`f01ada0`、后台界面`aeda9e2`（其后后台源未变）、小程序`0ddfcfa`。本轮文档维护未改业务源码或重跑测试；以下引用精确源日志及主流程收据，完整需求映射见[58项对照](../../huahai-iot-miniapp/docs/已确认需求实现与验收对照-20261016.md)。

已确认并实现：管理组归属按实际发生时冻结，换组后的迟到补传仍归原组；管理组统计保留发生时归属，停用塘的已发生事实仍计入。当前塘权限决定可看哪些事实，历史组名不授予其它塘权限。首放日期更正保留原作业及日期矛盾；旧已归档照片保留原归属、普通／异常类别与历史并提示所属轮次日期待核对，新照片在日期边界不能明确时保持未归档。后台照片正文保留关键信息，完整技术资料与三类历史默认折叠、可展开；换组弹窗只显示当前组和独立表单，未放宽写权限。

### 精确源验证

| 层次 | 结果与证据 |
|---|---|
| 后端纯测试 | `audit-f01ada0-pure.log`：130通过、1项明确取消选择、1条既有AnyIO警告；不称131项全跑 |
| 隔离PostgreSQL | 仅增测试的`7bb099c`精确70通过、1条既有警告、87.70秒；`audit-7bb099c-pg-tests.log`包含原68项和P03/P06两组合。产品源码仍f01ada0；前轮68项/80.86秒另保留，不seed canonical |
| 全新迁移 | `audit-f01ada0-pg-receipt.json`：62份初装、重复跳过62份；测试前主业务0、runtime非superuser／非BYPASSRLS，测试后一次性库已删除；测试产生的合成事实另计 |
| 后台界面 | `audit-aeda9e2-admin-tests.log`：8文件56例通过；同源types及build日志通过，保留既有large chunk警告 |
| 小程序 | `.local/page-audit/audit-0ddfcfa-tests.log`：24脚本通过，7组node:test合计74例，另含其它脚本断言；check70JS／46JSON／35路由／42WXML／44WXSS通过 |

新增两例在`tests/farm/test_lineage_remaining_postgres.py`：两来源混入C后死亡/分批捕捞再转D，保留两来源且不分摊死捕；已结束来源迟到补苗进入另一活动轮次，恢复源批次并保原塘结束、原因和差异，原命令重放不重复。该文件独立只读审查无High/Medium。最新`audit-7bb099c-pg-receipt.json`确认62迁移初装及重复跳过、受限角色、测试前业务0、临时库和DSN清理；新增测试未改变产品或日常数据库。

后端日志和收据位于本工程受忽略保护的`.local/farm-dev/`；小程序日志位于对应小程序工作区。曾出现的测试fixture／命令环境和旧可见性断言失败已经修正，最终结论以这里的精确源日志为准，不抹去阶段证据或把它们称为产品线上失败。

### 日常独立本机库与API

025～028已仅增量应用到本任务`127.0.0.1:55461`的`huahai_farm_local_20261015`；不调用prepare／seed，不导入旧微信记录或登记真实期初。4份SQL哈希核对、已有登记拒覆盖、单事务应用与登记、断言失败回滚已受控；收据`audit-local-migration-receipt.json`为PASS。下表仅证明迁移前后这7类计数一致，不代表后续界面演练后的全库仍无变化或所有旧行逐值相同。

| 主事实表 | 迁移前 | 迁移后 |
|---|---:|---:|
| business_records | 2291 | 2291 |
| record_revisions | 2910 | 2910 |
| photo_records | 423 | 423 |
| production_event_lines | 1864 | 1864 |
| inventory_ledger | 298 | 298 |
| unit_quantity_entries | 1720 | 1720 |
| production_units | 1179 | 1179 |

027新增1179条当前目录归属观察，仅证明观察时的组，不回填旧生产、库存或照片事实；不是鱼或饲料期初。单事务提交后如需退回旧schema，不能只做git revert代表数据库回退，应由主流程另行核定本机恢复方案。

两个已核匹配工作区的loopback API8941／8942已安全重启至`f01ada0`。`audit-final-runtime-receipt.json`记录两端OpenAPI200，`prepare_or_seed=false`、`schema_changes=false`、`other_processes_touched=false`；迁移与该次进程重启是不同操作。没有变更生产服务或原系统。

### 天气与指定页面

用户确认沿旧腾讯方式，只首页当前温度、湿度、天气与更新时间，不接7日、不存照片。原`config.weather.qqMapKey`已安全复用到受忽略保护的0600后端文件并登记本地密码本；未把Key写入源码、响应或日志，未改旧Key限制、账号权限或购买套餐。公开北京示例一次有Key查询成功：13℃、湿度96%、雨，腾讯时间`2026-10-17T11:10:00+08:00`；`tencent-weather-public-check.json`同时确认公开示例、未发送真实基地位置、未记录凭据值。该示例不写入基地天气页面。真实基地尚无坐标系与原位置绑定证明，实际基地天气继续待该证据，不把演练／北京冒充现场。[天气接入方案](../../huahai-iot-miniapp/docs/基地天气接入方案-20261016.md)

后台新合成公司“需求复核·本地演练”已进行一组→二组的指定操作：旧照片仍显示原一组、已归档NORMAL及日期待核对；关键正文与可展开技术历史分别核对。该公司有测试生产／照片等事实，不能全局声称0写入。

固定iPhone 15 Pro Max、79%／字体16／普通编译／热重载关，已新公司相册→详情看到原组和日期提示，天气基地AX按钮打开后取消；随后切回原UI公司、当前作业仍一号塘。`0ddfcfa`最后普通编译成功，AX和`audit-final-home.png`都显示“本人记录差异0笔”；tracked工程配置逐字节HEAD、private.condition空、9436无监听。工具仍曾偶发不同步，不因本次操作认定根治或新源35页全部状态完成。

`audit-original-ui-readonly.json`确认原UI公司记录仍v2、`2026-10-16T07:03:20.445000+00:00`、2修订、照片5；负责v1[A,B]、关注v1[C]、指标v2默认顺序保持。它仅证明该UI公司资料，不代表全库未因隔离测试改变。

该阶段剩余曾包括PDF按钮自动唤起与组合验收，其中部分已由10月17日下节补充；真实基地位置证据和天气、真实微信／真机相机定位与断网补传、现场设备／AI仍按相应条件验收。本轮无push、PR、main合并、部署、微信上传／提审／发布、旧数据迁移或原系统修改。

## 2026-10-17补充验收：f01ada0／1ab3358／62cb20b

产品后端f01ada0未改，后台当前1ab3358仅增加摘要时间的电脑时区；新增测试候选764df29在全新一次性库83 passed、1条既有warning、107.15秒。`acceptance17-pg-receipt.json`确认62迁移初装、重复按登记跳过62、测试前业务0、运行角色非superuser/非BYPASSRLS、seed=false和deleted=true，临时DSN已清理；日志`acceptance17-pg-tests.log`。历史31ce643的81通过/2失败属于授权关闭的未来到期约束（valid_until须未来）及screens开关测试准备，独审修正后重跑83，不拿失败候选作通过证明；旧7bb099c的70项及f01的68项各自保留版本。

小程序62cb20b的27测试入口、109 Node用例及其它脚本断言通过；check70JS/46JSON/35route/42WXML/44WXSS通过。对应小程序`.local/page-audit/acceptance17-candidate-tests.log`与`acceptance17-candidate-check.log`。4abbeea已包含共享401/加载锁25例及监测显示/401七例；6463aac仅隐藏可选单位null，62cb20b增加选择作业单元的按钮语义，均经独立审查。不把旧0ddfcfa的74例当新源回归，也旧aeda9e2的56项仍属前轮证据。后台1ab3358已独审并完成79文件574例/TS/build:api；只给RecordSummary有效toLocaleString结果附实际电脑时区，不改输入/ISO/业务日或后端。acceptance17-admin-checks-receipt.json记录的是提交前候选，源码SHA与1ab3358一致，测试/TS完整日志未另保留；构建日志acceptance17-admin-build.log保留，既有act/chunk warning不隐藏。

本任务日常独立库新增“页面验收17·本地合成”公司；脚本只在新UUID目录/网关做状态初始化，既有本地身份只新增该公司成员，未改原公司/身份权限。首次preflight因Docker内外端口映射判断写前中止，核新公司0行、归档收据并修正独审后显式重跑成功；不能将后续测试事实称全程零写入。双溶氧4.2/7.1与正式合成预警标明TEST_GENERATOR/TEST_ONLY、SUSPECT/UNVERIFIED、control_eligible=false，不是设备校准或控制ACK。

原生指定15ProMax、79%、字体16普通编译，分层证据如下：

- 32b2fe1：chooseMedia/saveFile合成PNG2912字节；短暂停止8941时原图可预览，普通编译仍同UUID，恢复后原命令同步。新公司只1photo/1receipt，SHA/bytes吻合，ALBUM/UNKNOWN/UNASSIGNED，不借上传日；不代称手机物理断网/相机/GPS。
- PDF前驱阶段及最终62cb均从真实按钮自动打开WPS完整四色1/1页，新xPB临时文件5642字节/hash匹配此前只读核实asset；最终未重查DBasset，未手动打开/修改默认处理器。本地阅读器缺口已闭合到最终源，非所有组合/手机验收。
- 4abbeea阶段：原生监测测点1先列4.2/北京时间12:27，切2趋势标题和7.1可见；使用monitor-final-visible与trend-two截图，旧two-probe-home错位图不作完整证明。
- 62cb20b：原生新作业页v3倒置分组、空单位隐藏已见，表单未提交；false/0由真实Page→HTTP检查。后台真实发布v3，sections倒置而fields/compute/events与v2相同，旧版不改。

受控真实Page→loopback HTTP仅为新公司死亡记录提交1笔更正：旧模板仍v1，系数3预览6而非v3公式的9，记录v1→v2，计算4→6；原人工0/原因/微秒/实际尾数5、塘账95及false/0保留，原生本机存储未改。随后后台指定复核人实际GUI复核内容v2，待复核列表3→2；原生已重读“已生效/已复核”、存量95，旧记录版本2/模板1、原分组/数5/计算6/人工0及原因可见。保存由Page→HTTP完成，原生仅重读，不能写成鼠标原生点击保存。

本机CGWindow真实bounds/ID辅助和AX焦点守卫已独审，首次phone准确截图成功，rawclick后退可用，Cua语义滚动可见；AX导航后仍偶有旧帧，Quartz rawscroll未证实滚动，不称彻底修复。SDK9436曾wildcard监听，立即关闭并CLI普通重开，未测业务，配置字节未改；未改vendor/系统权限/原helper。

收据及截图索引见[补充验收报告](../../huahai-iot-miniapp/docs/本地补充验收-20261017.md)，包括本工程`acceptance17-template-ui-receipt.json`、`acceptance17-review-saved.png`及小程序照片/PDF/Page→HTTP收据。最终62cb普通编译成功（LaunchTime2392ms、15ProMax71%/font16/热重载关），恢复原UI公司/一号塘/公司总览/本人差异0，旧AI待同步1未处理。acceptance17-final-readonly.json为COMPLETE/transaction_read_only=on/rollback：原UI v2/原微秒/2修订/5照片/负责v1[A,B]/关注v1[C]/指标v2逐项保持，新公司v2/模板1/死亡5/计算6/人工0/VERIFIED/塘账95匹配PageHTTP。1ab后台GUI已看见VERIFIED、5/6/0及发生接收时间America/New_York，使用acceptance17-review-final-timezone-visible.png完整图，浏览器恢复公司管理员/原公司/生产概览。小程序final-runtime COMPLETE确认配置逐字节beforeSDK和trackedHEAD、private.condition空、9436无监听，8941/8942 OpenAPI与4191均200；使用final62-home及AX，不用旧commonfinal-home错裁切图。真实微信、真机物理断网/拍照/GPS、现场设备/预警/AI及真实基地位置与天气仍另验；无push/PR/main合并/部署/微信上传或原系统修改。

## 历史准备阶段：d53f4c0／18bdf09（当时待凭据）

本节仅记录激活前阶段，不是当前凭据、登录或进程状态；后续事实见下一节。

用户已同意补真实微信登录。后端d53f4c0新增WechatCodeExchange及run_local注入，后台UI仍1ab3358；小程序产品JS仍62cb20b，测试候选18bdf09仅新增4例入口与package test链，不变原27入口。主微信按钮本来已有wx.login，本机localTest可用127.0.0.1:8941；不要求先有物理手机或远程部署，但实际官方交换必须有匹配AppSecret，非本机HTTPS/域名规则仍适用。

loader仅读取PRIVATE/wechat-login.json（PRIVATE为本工程.local/farm-dev），当前UID regular文件、0600、≤4096字节，键appid/app_secret且固定wx3532523752fe7543。缺配置503不外呼；用户填的wechat-login.pending.json不加载，须由主任务校验后激活。只使用现有Secret、不在聊天发送、不重置；本次文档未读取任何secret。微信身份不复用演练用户、不自动给公司权限，仍走申请确认/选择公司；旧测试入口保留。

精确定向：d53新Wechat60+原weather config7=67 PASS/1 warning/1.39s，日志.local/farm-dev/wechat-auth-config-regression.log。mini18完整28入口113 Node及旧自执行断言、check70/46/35/42/44 PASS；收据在小程序.local/page-audit/wechat-auth-regression-receipt.json，full-tests/check日志同前缀，real_wechat_called=false。4个入口测试仅mock wx.login/HTTP回调边界，真实f.api/session，不作为真实微信平台成功证据。

d53新84项一次性PG（原83+生产adapter真实ASGI/PG、fake官方HTTP边界1）已PASS/1既有warning/115.18s。wechat-auth-pg-receipt.json确认62初装/重复登记跳过62、受限角色、测试前业务0/seed=false/deleted=true，临时库和新DSN已删；log为wechat-auth-pg-tests.log，不将fake官方HTTP当实登。wechat-auth-network.json确认TLSv1.3/证书验证PASS，仅握手、未发HTTP/凭据/code。当时pending_secret_filled=false、active_config_exists=false，尚未启用配置。主任务曾运行受审helper一次，只替换核对PID/UID/cwd/exactargv/127监听后的本任务旧64074/24419；8941/88928、8942/88978加载d53，GET OpenAPI200/PID原子更新，wechat-auth-runtime.json为COMPLETE/BOTH_APIS_READY且secret_configured=false/noProbe/noPrepare/noSchemaChange/noOtherProcess。该时点SELECT-only/rollback收据wechat-auth-original-readonly.json确认原UI及company17与前次只读结果相同；当时仅尝试My导航、未退出/认证/申请。C-locale路径转义preflight曾写前拒绝，局部UTF-8元数据修正后通过、守卫未放宽。这些是激活前历史；当前配置、登录和目录接线见下一节，不再作为待用户填凭据的现状。

## 本阶段：3fae65f目录权限与真实微信登录

用户确认公司申请目录只能由本公司最高负责人或平台admin修改。`3fae65f`的GET缺行时返回关闭/version1，不创建目录；首次PATCH在原命令事务内懒初始化后CAS更新，写事务先重核`company.directory.update`。该动作列OWNER_ONLY，普通COMPANY_ADMIN即使有allow覆盖仍被拒，独立读动作不收紧；3个真实ASGI/PG目录测试另覆盖重放、过时版本、跨公司、读grant及context后撤任。后台可信主体由测试注入，不称真实人员后台端到端；未实测并发首次保存。

精确71定向纯测试PASS/1 warning/1.82s（微信60+天气7+目录4），见[日志](../.local/farm-dev/wechat-directory-pure.log)；全新87PG PASS/1 warning/163.97s，原84例保留再加3目录例，见[PG日志](../.local/farm-dev/wechat-directory-pg-tests.log)及[收据](../.local/farm-dev/wechat-directory-pg-receipt.json)。确认62初装/重复跳过62、运行角色非super/BYPASS、测试前业务0/无seed、临时库与新DSN已删。PG官方微信边界仍fake，不能当真实平台认证证据。

用户现有AppSecret已安全激活至ignored0600 active文件；[激活收据](../.local/farm-dev/wechat-credentials-activation.json)COMPLETE，pending保持、格式/AppID匹配，收据不记凭据值或哈希、激活不外呼；密码本只登记存储路径/用途，没有复制Secret。本次文档只读取安全收据字段，未读active/pending内容。激活后先受控加载d53，再由主任务从开发者工具原生主按钮完成真实wx code交换；[原生画面](../../huahai-iot-miniapp/.local/page-audit/wechat-live-authenticated-cua.png)及[安全身份收据](../.local/farm-dev/wechat-live-identity.json)核对VERIFIED_REAL_IDENTITY、目标AppID匹配、激活后新身份、IDENTITY会话1/有效公司成员0、未复用demo，收据无openid/code/token，核验事务rollback。成员0只指该核验时点，不能预断随后申请结果。

87PG通过后，主任务显式运行新受审helper；[目录运行收据](../.local/farm-dev/wechat-directory-runtime.json)为COMPLETE/BOTH_APIS_READY、3fae/secret_configured=true，固定旧55602/55643替换为8941/52656、8942/52724；UID/cwd/exactargv/loopback及PID原子更新核对、GET OpenAPI200。不发认证探针、不prepare/seed/迁移、不碰其他进程。此前只读基线仍绑定先前查询时点，未以此冒称本阶段重新回读原UI。

后续后台分页修复已本地提交ec25b48，27项FarmWorkspace定向/tsc/独审无H/M，4192实际选择合成公司17；不是旧1ab79文件574例的新源复跑。GUI平台admin将目录closedv1保存为公开truev2；[搜索结果/申请入口图](../../huahai-iot-miniapp/.local/page-audit/wechat-live-join-pending.png)不显示提交后状态，PENDING依据AX及[只读收据](../.local/farm-dev/wechat-live-pending-readonly.json)的pending1/member0、公开v2、read_only/rollback。批准FARMER/SCOPED后，AX读到已批准/可选公司和“塘与生产单元0个”，后台成员资源为空；[批准后汇总图](../../huahai-iot-miniapp/.local/page-audit/wechat-live-approved-no-units.png)仅可见0轮/无警，不以0轮推断0塘。随后只授A塘scope，memberv2、无base/group/B；原会话刷新后AX读到仅A、独立DO4.2/7.1及1条TEST_ONLY预警、B未出现；[授权后汇总图](../../huahai-iot-miniapp/.local/page-audit/wechat-live-scoped-a-home.png)仅见1轮/1合成警，不作为A名称/双DO/B隐藏的截图证据；只操作新合成公司。

该单A阶段未关闭照片/功能拒绝/撤权UI，也未重新查询原UI；后续问题与最终postflight见下一节，不能以此旧句覆盖最新核验。

## 收尾：20db本地修复与最终只读状态

范围撤空已实际执行，[只读收据](../.local/farm-dev/wechat-live-scope-revoked.json)确认新成员v4 ACTIVE/SCOPED、active_scopes0、observation_allowed=false、READ ONLY/rollback。旧版原生原会话unit页刷新后workspace/overview返回404/RESOURCE_NOT_FOUND，数量/DO消失但塘名/按钮残留，属于确定缺陷而非已通过的UI负例。

小程序20db04a仅unit JS/WXML和overview测试，精确该404清单塘内容/权限/匹配的当前选择，并按用户公司隔离标记该塘不可访问，防离线复活；不把任意404/网络失败当整公司撤权，不清队列/草稿/原件/公司照片。空态有加载提示或不可访问+重新读取/返回生产列表，不为详情虚构Tab。新6例先红4再绿；JS/测试阶段完整28入口119 Node及旧断言通过，两个源hash与20db相同；追加WXML后只再跑46相关/check70/46/35/42/44，未称新WXML全119重跑。两次production独审无H/M，[精确元数据收据](../../huahai-iot-miniapp/.local/page-audit/unit404-20db-exact-source.json)仅PASS_LOCAL_TESTS_ONLY。尝试普通编译时AX在Home、截图仍旧Unit，新20db加载和空态/返回按钮原生未确认，已请用户手动编译；不用错名图片当导航证明，也不把119当微信工具compiler验收。

主任务恢复A后，受审postflight已显式执行一次；[最终只读收据](../.local/farm-dev/wechat-live-postflight.json)COMPLETE/READ ONLY/on/rollback确认memberv5 APPROVED/FARMER/ACTIVE/SCOPED，仅A当前有效，production.observation显式DENY、photos.read无覆盖沿FARMER基线，未查询openid/code/token/session材料。[后台最终范围图](../../huahai-iot-miniapp/.local/page-audit/wechat-live-final-a-scope-browser.png)仅A勾选、基地/两组/B未选，截图后关闭且未再次保存。原UI记录v2/原微秒/2修订/5照片/职责关注指标逐项未变；合成17死亡v2/模板1/实际5/计算6/人工0及原因/VERIFIED/存量95与既有回执保持。只核固定对象，不泛称全库逐行审计，不代替照片/单功能UI拒绝或20db原生页操作。

照片访问、单功能UI负例和新版撤权空态仍待验；工具绘制/坐标局限保留，未称全部完成。[设备移动九条方案](FARM_DEVICE_RELOCATION_DESIGN_20261018.md)已业务确认及独审，efd261c仅本地设计提交，尚无业务/SQL/设备实现或现场验收。新认证及合成目录/会员/范围写入另记，不称零写入；未上线、未迁旧数据或修改原系统，真机相机GPS/物理断网、现场设备/AI及真实基地天气仍另验。详见[补充报告](../../huahai-iot-miniapp/docs/本地补充验收-20261017.md)末节。


## 2026-10-19 塘口持续预警：独立本地候选

本节仅说明新分支 `codex/pond-alerts-20261019`。后端／后台位于 `huahai-iot-platform-pond-alerts-20261019`，小程序位于同级 `huahai-iot-miniapp-pond-alerts-20261019`，分别从原候选 d2e178b／8ae9444 建立，不改变原工作区、原日常联调库、线上服务或真实设备。先前暂缓的点数、历史归组等缺口不在本轮扩大处理。

### 本轮确认

- 位置和类型是主信息。权限只覆盖同一基地几口塘时，页面统一显示基地，卡片和个人通知只显示塘号；跨基地权限逐条显示基地＋塘号。按完整有效塘授权计算，不能因为筛选单基地就隐去跨基地身份的位置信息。
- 默认接收人是所有有权查看该塘预警的当前有效成员，不授予额外数据权限。普通员工、旧管理角色均不因本功能自动取得规则修改权；`iot.alerts.configure` 仅明确授权或本公司最高负责人取得。
- 不打电话、不填写处置表单。个人“停止本次提醒”只静音自己的事件代际，风险保留、其他人继续；等级升级重新提醒，恢复后再次异常为新事件。
- 短暂超限即使在通知发出前恢复，仍通知并明确“曾发生异常，现已恢复”，保留原触发时间。
- 暂无病毒检测来源：仅本地显式病害演练，全部标明合成，不代表现场病例、不写正式事件和发件箱、不自动鸣音、不发微信。

### 数据和接口

068 增加规则、设置审计、持续状态、评价心跳、正式事件和事务发件箱；069 增加个人静音、一次性订阅授权账及逐人发送记录；070 增加入库事实消费账和受权事实流。全部保留公司强制RLS，个人静音和授权账还限制本人。规则配置沿用幂等命令、版本CAS及审计，无默认养殖阈值。

`/api/iot/farm/v1/organizations/{organization_id}` 下的新接口：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/alert-center` | 按当前塘权限查看正式事件，支持基地、塘、活动／全部筛选；返回监测覆盖和位置显示上下文 |
| GET／PUT | `/units/{unit_id}/alert-rules` | 读取／配置指标上下限、等级、持续／恢复／失联时间及通知策略 |
| POST | `/alert-center/{alert_id}/mute` | 只停止本人这一代提醒；请求含原命令ID和 `notification_generation`，升级冲突返回409 |
| GET | `/alert-notifications/config` | 真实模板未配置时返回NOT_CONFIGURED，不假装具备推送能力 |
| POST | `/alert-notifications/subscriptions` | 记录本人微信授权结果，不能指定他人的openid；客户端回报不等于服务端发送获准 |
| GET | `/alert-center/demo` | 仅显式local_test_mode且loopback可读的合成病害演练；只用当前授权塘 |

大屏使用 `/api/iot/admin/v1/screen-overview/pond-alerts`，走原SCREEN认证／已发布基地范围，再与农事塘权限求交，不借用旧匿名WebSocket、不要求后台入口权限、不自动创建账号或切换公司。大屏与后台都需要用户点击开启声音，可试听、关闭本浏览器本次声音；不是人员处理确认。

### 连续评价与通知

评价进程为 `python -m huahai_iot_farm.pond_alert_worker`；通知进程为 `scripts/farm/run_pond_alert_notifications.py`，二者独立，网络发信不阻塞规则判断。两个CLI均限制本机55461、新预警审计库前缀和受限runtime，拒绝其他连接目标；默认导入不启动。通知脚本还需显式 `--send`，本轮未使用真实发送。

通过持久入库事实反连接消费账逐条处理，支持有界分页后继续扫描，避免只读最新值漏掉扫描间隔内的低氧→恢复；评价、事件、消费账和发件箱同事务。当前接的是既有V2通道事实源，未新增旧V1事实桥。数据质量、标定、归属、新鲜度不合格时不认作正常；失联独立计时。探头已迁出原塘后不制造旧塘离线，不追加旧源通知，原未恢复风险保留并标来源变化。

微信适配固定官方地址，复用私密登录凭据，不在源码或日志保留密钥。模板语义映射为位置、预警类型、可选数值和时间；长位置保留塘号，长类型保留恢复后缀。普通订阅按一次授权一条计账；发送前重新校验公司／塘权限、最新规则和通知开关、个人静音及授权。进程间锁、逐收件人唯一记录和当前发件箱复验防重复；明确失败有限重试，结果未知不盲重发。微信接受不代表送达或用户已读。

可选服务配置为 `HUAI_FARM_ALERT_SETTINGS_FILE` 与 `HUAI_FARM_WECHAT_LOGIN_FILE`：前者是私密获准模板配置（`approved=true`、`template_id`、`field_map`、`miniprogram_state`），后者引用已有私密微信登录配置。两者都未配置时不启用外部发送；不在文档填写真实值。

### 验证与外部边界

已在全新预警专库演练87项迁移，原全局角色属性核对未变。后端实际PostgreSQL验收、前端全套测试和小程序原生编译的最终数量见本轮收尾记录；独立交叉审查发现的问题均逐项修复并复核。

已只读调用微信查询现有模板：本AppID模板数为0，未改账号配置、未发微信消息。因此真实后台通知、锁屏声音、实际大屏扬声器和真实探头端到端延迟尚未验收。没有探头的塘只能显示未接入，无法自动知道缺氧。阈值及采集上传周期仍由现场配置验证；本地仿真不等于现场保护已生效。本轮没有push、上传小程序、上线、设备控制或旧数据迁移。


### 本轮最终确认与验收收尾

新规则生效的最新确认覆盖此前候选的旧读数门：管理员启用／修改规则时，立即评估当前仍新鲜、质量及标定合格的最新读数，包括两秒前采集的值；持续／恢复起点取采样时间与生效时间中较晚者，不追溯已过时长。原采样时刻不变，重复旧样本不推进，过期仍只报断流，增量历史不重新通知。对应零持续立即报警、持续不抢跑、过期断流三项使用真实原始入库、latest投影及完整权限RPC验证。变更通知策略／其他指标不清溶氧计时，A→B→A不复活旧计时。

- 最终源码定向五文件136项通过，含48项规则／真实PG、28项通知及微信身份边界；独立只读交叉审查无剩余High／Medium。前一候选扩大回归1005通过、82项因未配置日常库或显式IAM验收环境跳过；最后生效语义变更后只复跑受影响136项，不沿用扩大套件为最后新逻辑的完整实测结论。
- 后台85文件751测试、TypeScript／API构建通过；小程序361 Node测试及74JS／49JSON／38路由／45WXML／48WXSS原生编译通过。没有把编译当真机声音验收。
- 87迁移完整新库安装完成，旧角色属性核对未变；初次审计库已删除，只保留最终预警专库。原后端和小程序工作区git均保持干净。本轮未对原日常库写业务或安装新DDL。
- 已实际运行受限评价CLI单步，未开启外部通知；通知脚本默认无 `--send` 时不读取发件箱、不消费授权。微信官方只读模板查询为0，配置变更0、发信0；凭据值扫描确认未进入可提交文件。
- 本地界面预览为 http://127.0.0.1:4195/farm-local.html ，只连新8955接口和专门合成公司；已由正常页面登录／选公司／进入塘口预警／查看病害演练。单基地34、35号塘卡不重复基地名，未配置和监测未启动如实显示。截图位于忽略的 `.local/pond-alerts/pond-alert-single-base-preview.png`。小程序仅新工作区私密config连接8955，原项目配置未改；未将微信开发者工具原工程切换或覆盖。

真实微信订阅消息与锁屏声音、物理探头、现场扬声器和端到端延迟仍未验收。没有发布或调用设备控制。
