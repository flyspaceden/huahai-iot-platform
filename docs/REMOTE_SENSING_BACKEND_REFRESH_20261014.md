# 后台独立遥感周期处理

用户要求获取、分析和更新由后台独立完成，不依赖Codex或AI Agent。沿用平冈、茂名电白现有样区、20米网格、候选水面方法及临时关联；其他大屏内容、统计、采集、设备和公司权限保持。集成来源为当前线上饲料知识库候选99bdf46及其文档头c4f296a，保留已发布的感知稳定性、按需详情与六小时查询修复。

## 执行与存储

- 内网IoT主机无公网出口，网站服务器可以访问Earth Search与S3。网站服务器使用独立无登录用户执行公开目录查询、SCL/云影检查、多光谱分析与WebP生成，不持有管理账号或数据库凭据。
- 独立虚拟环境锁定Rasterio、NumPy、SciPy、Shapely、Pillow及传递依赖；不修改现有API虚拟环境。固定C1集合与S3桶，逐波段检查CRS、网格、完整范围、DN类型及资产/内嵌scale-offset，无法确认时保留原图。完整场景每期最多8幅，部分瓦片不占该额度。
- systemd每天01:30 UTC轻量判断到期，实际目录获取与分析每五个日历日一次；失败次日重试，Persistent补查错过的启动。未到期不访问影像源，不改变上次检查时间。任务有互斥锁、内存/CPU和运行时限。
- 有效覆盖至少90%，水面提取MNDWI>0.05、NDWI>0、NDVI<0.25；四邻域、5至100亩、填充率及长宽比筛选，并排除未知边缘。只认影像当日可见水面，候选始终待核验；不推断晒塘、养殖用途、归属或量化水质。
- systemd固定root收尾步骤仅负责私网交付。低权限处理进程没有sudo或SSH密钥权限；交付器通过现有私网运维链路调用固定导入器，不能传入命令或文件路径。
- IoT导入器使用系统Python的-I -S与root私有stdlib存储模块/种子，不加载应用venv或栅格解析库。只接收两处既有绑定，校验影像/数据摘要、面积、日期、候选与范围；拒绝倒退、篡改或跨基地结果。
- 不可变数据、影像和证据文件先落盘并fsync目录，最后原子切换current.json。接口按指针版本自动失效缓存，无需每五天重启API；保留旧资源以服务仍在打开的旧版本。未管理的既有样区继续保留。

网站工作目录为/var/lib/huahai-remote-sensing/work，仅任务用户可写；网站current由root交付确认后写入，root:job的2750父目录保证任务后续可读。IoT数据目录root:API组2750，API只读；私有导入代码和种子仅root可读。每期即使没有合格新图，也保存检查时间、下次计划、失败/保留原因与场景证据。

## 大屏与权限

遥感摘要和原弹窗新增服务器自动检查状态、最近/下次时间及保留原因。影像日期仍是拍摄日期，新增检查时间不冒充新影像；复核不熄灯、不重置已选候选或地图缩放。新版本仍由原会话、组织及基地授权保护，TEMPORARY/UNCONFIRMED/PLATFORM_ONLY不变，未确认样区不向公司返回。没有新增公网写接口或代理白名单。

## 验证与发布门禁

相关后台31项、前端7文件90项、TypeScript及API构建通过；覆盖质量拒收、失败重试、完整场景额度、校准、缺范围波段、3×3水斑=3600平方米/5.4亩的分析/图片/原子安装、断电目录持久化顺序、迟到与倒退拒绝及旧版本保留。安装器中断、就绪失败恢复、重复回退、混合缺文件状态与漂移拒绝有独立场景检查。

发布顺序为精确只读前检、IoT读取/私有导入器、网站任务与未启用unit、服务器真实首轮和同用户NOT_DUE检查、启用Persistent定时器、前端状态展示。各阶段使用精确manifest和共享发布锁，保留旧reader与静态入口。出错先停新任务，再恢复旧reader并确保API就绪，必要时恢复前端；新增影像和数据保留，不回退数据库或设备。

后台首轮及定时器核验完成后，通过automation_update将原Codex heartbeat“阳江茂名遥感每五天更新”（id=automation）设为PAUSED，并再读配置确认，保留原prompt、规则与目标聊天，避免两个调度器更新同一数据。

## 正式发布与服务器实测

北京时间2026-10-15完成正式发布。代码候选为34f46e70ef10fa7438f431276dcffa0870298d16，来自当前生产饲料知识库文档头c4f296a。后台manifest SHA为f841c63e6d74ae6f8b2d776217230056082a804d44bb6d6df53f6e21ecd6e9ba，前端manifest SHA为9c350b6cae8d9095ebfa8d6e14ae01d6bfcf6f2149c0485cdd953e3782efd5d1。封装逐字节对应冻结提交，独立只读复核无剩余High/Medium，安装器10项故障/回退检查通过。

- IoT八个固定文件与网站任务十一个固定文件分别DRY_RUN_READY、APPLIED；API重启后readyz=200。后台备份在/data/backups/huahai-remote-refresh-20261014/iot和edge，静态备份在其frontend子目录，均有精确manifest/安装器/收据。
- 独立worker uid=992首次真实查询/获取后，两地均NO_USABLE_IMAGE。root固定交付器得到IoT PUBLISHED，当前指针SHA为3ed1f73db28f511946dd1c276d9386cdc2ed32dcb094809b540ce4767eb75c13；网站和IoT一致，服务Result=success。该收据确认检查状态交付，不代表新一期影像已发布。
- 检查时间为2026-10-15 10:18:29（北京）；两地下一次获取检查为2026-10-20 09:30。Pinggang保留2026-10-10、245候选/2392.8亩；Maoming保留2026-09-30、40候选/1033.8亩。最新平冈场景未完整覆盖样区；茂名最新完整场景有效覆盖88.97%，不足90%，因此没有用检查日期替换影像日期。
- 同一systemd worker再次启动输出NOT_DUE，pending为跳过状态，current字节保持。以实际任务用户验证其能读取root:job的current、仅能写work，不能改current父目录；实际API用户能读取目录和当前数据，不能写store或读取root私有导入模块。
- 在服务器以同一低权限用户，重新获取两地已知C1真实场景的SCL与五个波段，走完整校准/水面筛选/WebP生成路径，分别复现245候选/2392.8亩/90.81%及40候选/1033.8亩/98.78%。仅保存复算证据，未把相同日期重新发布成新图。
- huahai-remote-sensing.timer为enabled/active、Persistent=yes，每天01:30 UTC只作到期守卫；下次轻量守卫为北京时间10月16日09:30，真正获取仍按10月20日到期时间。未重启服务器做破坏性测试，不能把配置持久化等同重启演练或长期成功运行。
- 前端八资源APPLIED且逐资源SNI/大小/SHA与匿名401门禁通过，入口SHA从a8bb8f47c7e72b5516341cf7f8bc635df9cac1b8695a9bec326aef366ad1ee62切至a88f6990d73ed3868de61848be78dc9310f730f9fcdb834bae80b2a623c7c0b3。正式登录页阳江、茂名弹窗分别显示对应数据、影像日期、自动检查时间和保留原因，饲料知识库仍在。
- 发布前后screen-overview数据逐项相同，13基地/2已发布/15网关/130传感器及本站0提醒保持；数据库函数定义/ACL/索引/大屏配置指纹一致，screens.py、screens_channels.py、采集和两侧代理配置保持。六小时真实HTTP200约2.942秒、48桶715样本通过；目录/两地详情/影像匿名均401，不重算或迁移历史记录。

证据位于本工作树忽略目录outputs/remote-refresh，含manifest/安装器、各阶段stdout/stderr、job-first-state、same-worker-not-due、server-historical-replay、iot-store-audit、integrity、正式API与两地截图。每次实际服务器变更已即时记录到本地忽略的docs/operations/阿里云部署.md。独立本地源库没有配置Git远端，本次为精确服务器交付，不宣称GitHub CI或PR验收。

方法参照[Element84校准说明](https://github.com/Element84/earth-search#gainoffset-in-items-after-jan-25-2022)与[STAC Raster定义](https://github.com/stac-extensions/raster)。五天为检查周期，不保证五天得到无云影像；下一个完整周期、现场精度与真实公司账号仍需后续验收。
