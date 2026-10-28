# 农户业务本地实现

本包仅在显式 `create_farm_app(...)` 或 `install_farm_routes(app, service=...)` 时安装，新接口前缀 `/api/iot/farm/v1`。既有设备控制、设备执行/预留额度、旧微信账号及记录不由本包改写。正式设计仍以工作区上级 `outputs/确权小程序整合/` 中的批准文档为准。

管理服务的生产工厂另支持显式 `HUAI_FARM_ENABLED=true`，通过 `build_farm_runtime` 同时装配农事路由、细分功能权限和大屏只读塘口预警；默认关闭，关闭时不读取农事配置。配置契约见[管理部署文档的本地候选说明](../../docs/admin/DEPLOYMENT.md#农事与塘口预警装配本地候选未部署)。这只是装配入口，不自动启动预警／塘图工作进程、微信发送或设备控制，也不自动配置微信登录、天气、塘图识别等外部服务。

## 工厂和边界

```python
from huahai_iot_farm import create_farm_app

app = create_farm_app(
    connect_factory,
    private_storage_root=private_directory,
    local_test_mode=False,
    iam_authenticator=trusted_iam_callback,
    iot_reader=authorized_read_adapter,
)
```

`connect_factory` 必须使用非表所有者、非 superuser、无 BYPASSRLS 的专用运行角色。公司边界由 forced RLS 保护；每个外部查询在 SQL 中继续应用成员资源范围和原 IAM 基地范围交集。真实微信登录仅接收服务端 code exchange 返回的 appid/openid，客户端不可指定可信身份。未配置 exchange 时明确不可用。IAM 身份切公司不签发农户 Bearer，也不将平台最高权限例外扩展成普通生产业务豁免。

平台最高权限可信标志只接受既有 IAM callback 的 `platform_super_admin is True`，仅用于当前 URL 公司的人员、权限和目录管理；公司最高负责人不能跨公司。公司最高资格由显式公司绑定与当前有效 IAM 身份确定，事务内通过无参数窄 RPC 重读，不能只凭业务 `COMPANY_ADMIN` 角色或客户端标志。固定功能目录见 `permissions.py`，成员显式允许/禁止以职责基线为基础覆盖，权限变更使用成员版本 CAS 和不可变审计；最高管理动作不可通过普通 grants 转授。资源范围和功能授权分别校验。

尚无业务映射的当前 IAM 公司最高/平台最高首次访问时，通过窄 RPC 创建其独立操作者并留不可变审计。未加入公司的公司最高仅取得 `PERMISSION_OWNER` 管理上下文，不自动取得生产或库存权限。最高可显式 `POST /organizations/{org}/members/from-admin` 纳入本公司有效 IAM 员工，固定字段为 `client_command_id/admin_user_id/role_code/scope_mode`，返回成员及 `identity_kind=IAM_SEPARATE`；已有关系需走原 CAS 编辑，纳入不会覆盖原权限，也不按姓名、手机或微信身份合并。SCOPED 新成员没有自动资源范围。普通公司最高不能纳入其他公司或平台全局账号，平台最高也不能把没有目标公司范围的人员当作该公司员工。

## 事实与修订

每次放养、补苗、流转、捕捞、死亡、投喂、结束及仓库动作保存独立 typed 行。成功命令回执、修订、数量账和生命周期依据在同一 Serializable 事务提交；序列化冲突有限重试。同一命令不同内容返回 409。更正反向旧效果再追加新效果，不覆盖原行；复核只标记确切版本，不重复入账。负责人资格在提交时冻结免复核判定。

混塘来源关系和塘期数量分开，来源余额不分摊。只有全部可能持有来源的去向都结束才自动结束。普通迟到记录不重开；有新养殖去向的迟到流转可有依据恢复。撤销错误结束且存在新轮时保留两轮并标冲突。首次放养完全误填、没有后续生产事实时将轮次标 VOIDED、原批次有依据 CANCELLED，保留照片、原归档和全部历史；已有后续事实则保留并标差异。VOIDED 轮次的新迟到依赖被明确拒绝，成功旧命令仍能重放原回执。

单位数量未知时读模型返回 `count=null` / `weight_kg=null` 与完整性标记，已知账条目另外保留 `known_count_delta` 等字段。不能把缺少某量纲的部分合计当作精确余量。

仓库发料扣账一次；组分料及实际投喂只改变领用去向。退料冻结原领料/分料版本。撤销来源不让仍有效的实际用料与退料消失；形成负去向量和差异供核对。

## 私有文件和任务

文件位于指定的私有目录，运行时不返回对象 key。上传票据服务端校验 15 分钟期限，上传、校验完成、照片归档分别记录。原件通过排他创建保留，并发不同字节不会覆盖。下载URI只含公司及文件编号，120秒签名授权经`X-Farm-Media-Grant`传递，还须当前正常Cookie／Bearer；同步检查公司成员、记录／照片权限及撤销状态。旧签名路径410，撤销照片不能借生产附件关联继续获取文件。

后台文件授权绑定签发时的IAM账号和确切会话，每次下载用当前Cookie重新认证同一会话、当前公司的后台使用面及原IAM范围；小程序须正常Bearer且与授权中的用户及确切会话一致，不再由授权重建身份。农户下载事务继续重读当前业务身份ACTIVE、公司会话期限及撤销状态。PDF／点数的结果和仅用于任务的原始输入都复验对应read权限与任务所有者，结果也检查当前输入授权；有效生产附件或公司照片按其实际用途授权。create与read仍分别授权，后台处理仅在服务器当前任务上下文以该任务create权限读取原始输入，不给普通下载增加read。配套客户端及本地验收见[媒体请求头授权](../../docs/MEDIA_ACCESS_HEADER_SECURITY_20261028.md)。

照片内容与归属分别版本化。新照片只能使用本人上传的文件，共享查看不会赋予复制他人文件为本人照片的写权。WGS84/GCJ02 在匹配时使用既有后台同源纯算法转换到边界坐标系，原始坐标和坐标系不覆写；跨坐标系匹配在照片和边界精度之外额外保留 2 米转换余量，并检查凹边界不能穿过精度包围框。仅在精度范围内塘和轮次唯一时自动关联；缺位置、多候选、冲突或作废轮次不猜测归属。多个来源可同时关联照片。人工更正不被自动覆盖。

照片按所属基地当地拍摄日分组。021 首次能确认基地时冻结 IANA 时区及拍摄日，缺拍摄时刻／基地／旧日期依据时保留未知，不用上传时间或手机日期补齐。显式拍摄时间／归属更正保留旧版本并据新明确基地生成新依据。用户后续确认的 AUTO A→B 更正由追加022实现：可靠新基地与旧依据基地不同时按正确 B 基地当地日追加版本；同一基地的设置变化或普通自动重试不移动旧日。未知基地不猜，旧 NULL 日期指针不因自动任务而回填。日期版本只能经原事务内窄函数写入，运行角色不可直写。

本地 PDF 整理器使用可选 documents 依赖中的 reportlab 与 pypdf，保持输入顺序和全部 PDF 页面；拒绝加密、损坏、超页数或超输出限制。推理服务通过 `counting_provider` 注入，必须明确 `is_ready()` 且结果带模型版本；未配置或未验证时不接受任务。AI点数不写真实存量。

PDF整理、AI点数及资料导入仍使用HTTP后台任务，任务状态和输入／结果均持久化，不承诺这几类任务的进程崩溃恢复。预警扫描、通知、24小时天气和塘图另有独立任务入口，复用正式API的受限工厂及原队列规则；配置、重启与恢复边界见[运行候选及本地演练](../../docs/FARM_RUNTIME_READINESS_20261027.md)。外部对象存储及真实供应商运行仍须单独配置和验收。

## 验证

完整 `tests/farm` 的部分原夹具会执行 `seed_local_fixture()` 并写入 canonical 测试目录，不能在保留现有 UI 验收资料时直接运行。本轮照片增量只在专用 PostgreSQL 中创建独立 UUID 公司、基地和人员，使用以下隔离范围：

```sh
PYTHONPATH=src .venv/bin/python -m pytest -q \
  tests/farm/test_photo_capture_dates.py \
  tests/farm/test_photo_date_filters.py \
  tests/farm/test_photo_legacy_regressions.py \
  tests/farm/test_photo_auto_capture_dates.py
```

测试连接必须是本任务 `127.0.0.1:55461/huahai_farm_local_20261015`，API 使用 `huahai_farm_runtime`；夹具拒绝其他库，不清空共享表，原10项照片断言在隔离目录复用且 monkeypatch 自动恢复。022 最终定向20项及56迁移首次／重复准备证据见 [本地整合记录](../../docs/FARM_MINIAPP_LOCAL_20261015.md)，前18项与55迁移历史证据保留；不是完整 `tests/farm` 本轮重跑结论。真实部署、旧库、微信真机、未完成原生视觉与外部推理服务不在这组本地证据内。

最终照片确认（2026-10-15，覆盖原设计的未归档隐私限制）：当前公司的有效成员默认具有 photos.read，可只读查看本公司全部照片，包括其他塘和未归档照片、对应内容/归属历史及私有原件。生产资源范围仍控制塘工作台、批次及其他生产数据。上传、更正、撤销分别检查动作权限，非作者查看不产生更正/撤销权限；更正他人仍只允许公司指定负责人。跨公司不共享。自动任务按完整公司候选判断唯一性，不因触发者的塘范围改变事实；A塘员工照片若唯一属于同公司B塘会自动归B，多候选仍未归档。

照片列表支持 category_code、带时区的 capture_from/capture_to、assignment_state、unit_id 和稳定游标，unit_options 仅提供公司照片归属名称，不向生产目录添加无权单元。权限范围编辑保留原授权时间窗，新未来授权在 valid_from 前不生效；未改变的窗口保留原 scope_id。

IoT 单元预警、基地预警及已审核建议使用 018 的真实来源 keyset：按发生/生成时间及真实唯一主键翻页，每页重验资源范围，游标绑定当前公司、操作者、成员版本、有效范围和过滤条件。预警支持 status、带时区 time_from/time_to；建议只读取仍有效的 APPROVED 事实。原有读取 RPC 保留兼容。快照和趋势为有界读取，has_more=false，超过读取上限明确 truncated，不返回虚假的下一页能力。

020 另外只读现有大屏水质联调表 `iot.water_monitor_commissioning` 的最后保存事件，路径为单元／基地的 `/water-monitor`。不调用原大屏 GET 的初始化、评估或状态写入，也不合入 TEST_ONLY 模拟病害状态。返回 DEVICE、FIELD_UNVERIFIED、COMMISSIONING、ON_REFRESH、配置／保存版本和保存时间；原源最多保留 100 条事件，明确 `history_complete=false`，不提供完整历史分页。源表缺失或该基地无保存配置时明确 NOT_CONFIGURED，不创建替代状态。只投影事件与必要关联证据，不返回正常通道遥测或配置说明。单元事件须由当前配置时期、精确冻结物理配置及事件发生时的测点绑定共同证明；无法证明点位的旧事件仅在拥有完整基地范围的视图显示。运行角色只能调用窄 RPC，不能直接读取原保存状态表。

## 首页聚合、负责与关注（023＋024）

`overview.py`在既有组织上下文中提供`GET /overview`。`scope`为`COMPANY`、`RESPONSIBLE`或`FOLLOWING`，可带`station_id/group_id/unit_id`及分页参数；各筛选仍经资源校验，职责和关注再与当前授权单元求交，不扩大权限。摘要按完整授权过滤集合计数，单元页通过`units`分页，返回`generated_at`、北京时间`business_date`、`timezone`、`metric_codes`、`coverage`及逐模块`modules`。生产、照片、仓库、复核、遥测和正式预警分别检查功能权限，缺失／失败不造零。

`GET/PUT /overview-settings`读取／保存公司有序指标，默认41206／41201／41202／41207；候选来自真实数值指标注册表，1至12个不重复指标，写入要求独立`overview.configure`。同指标多探头按测点／网关／通道分别返回，不平均，保留采样时间、质量、标定、来源；`freshness_policy=UNCONFIGURED`时不自行设过期阈值。

`GET /responsibility-resources`及`GET/PUT /members/{membership_id}/responsibilities`同时要求`members.read`与独立`members.responsibility_manage`，继续限制原IAM基地范围。`GET/PUT /me/follows`只操作本人清单，候选限当前可见单元。两个清单分表保存，均不能替代`member_scopes`或`bootstrap`授权目录。PUT带`client_command_id`、`expected_version`及`unit_ids`；指标PUT改用`metric_codes`，沿用事务、CAS、幂等回执和不可变前后值审计。

023增加`member_responsibilities`、`member_follows`、`overview_settings`、`overview_configuration_audits`，全部强制公司RLS，关注另有本人限制，审计只追加。其已应用SHA为`f6e553ea1ffa4683421ac44c280c1120e6e11bffa07314ebd61ca63a3624b187`，不得为修复重写；024追加替换`farm.overview_iot`，校验最新指针及事件的基地／网关归属，SHA为`2d16be07b97cc449785e0896a802f2b5099960719cdcc933ee2654e4cadfc523`。正式来源通过窄函数只读，不调用大屏初始化／评估；该联合查询的`psycopg`错误在savepoint内回滚，有对应读权的遥测／预警共同标记ERROR，已计算的其他授权农事模块可继续返回，不泛称任意模块异常均已隔离。

库存和复核／差异按实际过滤资源求交；VOID没有新typed行时仍按保留的原修订证明资源归属。公司照片共享读取与生产单元范围独立；国内首页“今日”使用Asia/Shanghai，照片统计继续读取冻结拍摄日，不改旧照片日期或归档历史。

当前代码已本地提交于核心／SQL `897f967`、后台`b5d4429`，未push或部署；9项overview纯／真实PG专项在精确提交重新通过（12.05秒、1条既有警告）。独立一次性库58迁移首装／重复跳过／业务0及运行权限检查已完成，无seed canonical，库已删除。UI专用公司的界面验收没有新增生产／库存／照片事实，PG专项则明确在独立UUID公司创建合成业务事实；023安装前后2169相等不代表测试后全库仍2169。真实浏览器、小程序`9954722`指定原生闭环及收尾见[首页本地实现与验证](../../../huahai-iot-miniapp/docs/关键数据首页本地实现与验证-20261016.md)。这不是旧`tests/farm`或生产部署重新通过的结论。
