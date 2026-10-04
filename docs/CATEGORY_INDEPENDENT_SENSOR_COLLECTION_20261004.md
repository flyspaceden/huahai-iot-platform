# 基地类别不限制传感器采集：需求调整与上线

日期：2026-10-04（America/New_York）。用户明确要求：无论登记为什么基地，所有受支持传感器都能采集，不因基地类别限制。本记录替代此前建议将永兴改为MIXED的方案；基地不需要重分类。

## 规则

基地类别及既有`allowed_station_types`只作为业务/推荐场景说明。采集配置、旧传感器建档/标定准入、TCP/MQTT/V2入库均不再以该字段拒绝指标。保留注册指标、单位、协议、CRC/解码、真实来源、设备身份、权限/公司基地隔离、绑定版本、标定审批及量程校验。未标定数据仍SUSPECT/UNVERIFIED，不自动控制设备。疾病模型/控制策略的领域选择不因此扩展。

不改指标登记版本或允许类型数组，不改永兴AQUACULTURE类别，不清空任何设备队列、日志、配置，不改密码/地址/固件。`sensor_config/019`尚未部署，已去掉类别判断，保留单位/登记状态预检查。新增020可用于尚未安装019的服务器，也可清除旧019中的类别判断；保留原单活动旧传感器约束、锁和标定审批流程。

## 独立、最小上线

- Python仅3个文件：`metadata.py`、`mqtt_storage.py`、`mqtt_v2_storage.py`。线上旧SHA依次为`90f4f6ab...`、`81444d3c...`、`2044c765...`，安装前逐文件比对，正式重启采集入口/通道worker，不改Broker账号。
- SQL仅`sensor_config/020_category_independent_collection.sql`，修改旧建档/标定函数的类别条件，其他审批规则原样保留。未部署凭据014/profile004、未部署019预览功能或应用1.2.0。
- 界面从实际已上线605af45另建隔离工作树，仅修改ProtocolWorkspace说明/推荐场景标签；没有把c48bdb3凭据候选UI混入生产。
- r2包SHA256 `91fd8e45e7c67ae8ee09902088ab249b8b22653c72fa5aebfe2493a956a6f61a`；12文件摘要核验，schema/runtime/static均dry-run后APPLIED。r1构建时尚未校正备份容器名，保留但未上传/应用。
- 私有完整库备份`/data/backups/huahai-category-collection-db-20261004-r2/huahai_iot.dump`，父目录0700/文件0600，SHA256 `5f79f296e073ba23e638139f4d8d62ae74a11b208fab632e9e0566c6e341e735`。旧函数及源基线亦有私有备份；密码仅经环境交付pg_dump，不在命令参数、聊天或输出。
- Python回退目录`/data/backups/huahai-category-runtime-20261004-r2`，manifest SHA256 `62acac700a4ae41245edfa665d0ef4026120e96fe746cab14e9863b0907c86d4`。首个apply因schema备份仍持有共享发布锁而拒绝，未改源文件；等其完成后同包重试成功，没有绕过锁。
- 静态回退目录`/var/backups/huahai-iot-admin-static/category-collection-20261004-r2`；index `5d42eb...`→`5e51cda380e9412bfd134cf5dcb861ad63b7576bf1d530558720ff401e466261`。没有改Nginx/官网/端口。仅阶段目录/静态内容写入。
- 线上协议版本/身份/采集配置版本计数仍为49/2/19，永兴仍AQUACULTURE，配置6/6，身份版本2 ACTIVE/SYNCED，应用仍1.1.0。5个相关服务active。

## 五针后台不显示的第二原因：读查询超时

分类修复后，土壤积压样本开始STORED；随后已有当前配置6的实时7项数据。但正常HTTPS管理员登录后`telemetry/latest`仍返回409/DATABASE_OPERATION_REJECTED。

使用正常登录产生的会话，在原管理LOGIN/RPC/IAM范围下只读复现：底层SQLSTATE57014，即5秒statement_timeout；无超时的同一RPC有7项，授权目录查询正常。实验仍保留5秒限制：jit=off仍超时；force_generic_plan在约0.603秒返回相同7项。更换CTE物化没有改善，不采用该推测性修改。

新增`screens/006_channel_query_generic_plan.sql`只给固定RPC设置函数级`plan_cache_mode=force_generic_plan`，不更改SQL过滤/权限/绑定、输出、全局规划设置或超时。函数原定义MD5 `391c1126e8a48a5c46bf87cfdb3b7021`比对后保存到私有`/data/backups/huahai-telemetry-generic-plan-20261004/function-before.sql`，再应用。真实正常HTTPS复测：最新数据200/7项约1.97秒，独立屏snapshot200约1.99秒。不是通过新造会话/授权或调高超时来绕过问题。

## 真数据与剩余EC事项

- 北京时间05:09先看到34条历史积压补传，明确没有称为当前采样。
- 05:12起确认当前采样恢复；05:34的最新API有土壤温度27.4℃、湿度100%VWC、土壤EC0.157mS/cm、土壤pH5.8、水温27.9℃、水体pH7.4、溶氧4.03mg/L。各自设备时间保留，数值是当时样本，非标定结果。
- 操作人员“能读五针、后台看不到”反馈已由实际入库＋受保护最新/屏幕API验证解决。实际浏览器DOM尚未重新独立截图，界面文件摘要已核对。
- 独立EC探头当前配置地址04，尚无41204有效新入库。受控只读试读任务`660d339b-6398-41e6-be04-8ca6b2c6f465`按已审核配置读04/FC03/0000/count1，未改地址；服务器SENT但未取得设备结果，不能等同“已实际执行/无回复”。新网关没有硬件改地址的后台确认记录，不能由配置填04推断探头硬件就是04。需现场核实真实地址及是否读回确认，不能盲目群发写地址或扫描猜测。
- 还有旧队列报文的DECODED_VALUE_INVALID，保留错误与原始证据，不伪造入库或清除队列。不能在没有对应报文时把所有该错误归到EC探头。

## 验证

- 六种基地的相同土壤配置均可发布/入库，拒绝未登记/错误单位/错误权限/错误身份和未确认指标的规则仍生效。
- 类别/入库/元数据/配置API/标定专项47 passed/1 skipped，跳过项为未配置独立标定集成DB；另一设备专项33 passed/2 skipped，跳过Broker/TDengine；未声称这些外部项通过。
- RPC最新/历史、跨站拒绝、过期范围、函数规划设置及自动屏发布15 passed。
- 实际发布的隔离前端300 passed/44 files，类型检查/API构建/地图引用通过。Python相关源码Ruff/编译、diff检查通过。

后续回退须恢复精确旧源/函数设置，保留新写入数据与设备队列。普通支持型号接入仍沿用后台数据配置流程，不因为本次规则改动要求重新传盒子程序。
