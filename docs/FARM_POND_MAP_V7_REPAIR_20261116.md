# 基地图识别V7修复与分层验收

用户授权：修复永兴原图自动识别失败，后台和小程序分别测试，独立审查后部署；与“评估确权与物联网数据打通”协调避免发布冲突。

## 已核实的故障

原图map b4224830-ee27-4552-9ae2-8d01cdd585ae、asset58d339a6-8dac-4bff-a592-9f4838d14c5e、SHA a59b0c8d311b2942c024553312a615954d93bc75fb66ed9bd6f271d2a12559bd，仍是原JPEG2500×1755／380350字节，未重复上传。原任务37e64421-6d75-44ce-8891-2e5be4970376保持UNKNOWN／POND_MAP_RESULT_INVALID、attempt1、result_json=NULL、0items。

实际取证发现旧代码把流式协议、JSON、容器和字段校验统一折叠成同一个错误，未保存模型原文；DB、失败时间窗journal和私有目录均没有原回包。因此不能声称已追溯本任务具体拒绝字段，也不能用10月旧图测试冒充本次回包。

官方[结构化输出说明](https://help.aliyun.com/zh/model-studio/qwen-structured-output)明确图像输入的JSON Schema会降级为普通JSON，不能用改一个参数代替严格本地校验。V7选择更简单的固定scans／items／uncertainties输出：扫描摘要与逐塘观察分开，逐条crop_id、字段、风险、500条总限、坐标/core和空区完整性仍校验；只变容器，原字面塘号面积不猜测或补全。旧合法格式仍走已有兼容门，缺扫描依据不得声称完整。

## 最小实现与安全边界

只修改provider、worker并新增私有response_archive三模块；无Schema、共享用户权限模块或客户端源变化。原UNKNOWN与attempt保持，不重排队、不只换命令绕收费锁；新处理版本pond-map-v7代表真实新契约。

同一实际调用在流解析前私有有界留存传输read返回的字节，绑定org／map／job／asset／imageSHA／provider／model／profile／版本。目录700、文件600、不可覆盖，最多8MiB+1并明确partial／truncated；不存请求头、token或请求正文，仅存请求SHA／长度。诊断只留安全阶段与字段路径、不留输入值；不是完整TCP抓包或网络首字节证明。没有公开原始响应URL。

档案准备须先于STARTED；close／fsync失败不得签EXTRACTION成功。默认实际transport保持同一次连接，错误／断流／超限不重连、不续写、不部分写库。所有百炼候选继续质量复核与人工确认双门，不自动建塘或改塘面积。

## 当前验证状态

候选在.local/pond-map-fix-20261116/。真实API278基线加三文件成为279；实际worker旧263基线独立加相同overlay成为264，不能用API整树覆盖worker。最终三模块Ruff通过、498纯测通过；独立498＋6反例通过，C0/H0/M0。格式v2与已审v1三AST逐字等价，094b0ff1…最终冻结与格式链独立复核通过。

own PG16在127.0.0.1:56516，只有schema及已正式r1 SQL和合成业务数据，没有生产业务行。API279层实际PG／RLS／worker21＋真provider合成transport3例通过；后台正常IAM密码/TOTP/cookie/CSRF及小程序受控WeChat交换后真实业务session，经真实HTTP读同map/job/items和原件，403／409／切范围及人工更正同ID均通过。本地浏览器也已看到原图、候选和人工确认门，图片和响应都明确标合成，不代表真实识别准确率。

另补完整worker264独立进程兼容层：API279正常IAM创建三张不同SHA的新合成图和任务，分别由264自己的runtime builder／service／repository／permissions消费；有效结果6条全待核对、非法结果与archive.close失败均UNKNOWN／无EXTRACTION或候选，每案transport1，失败后再次显式claim不外呼。原r2d后台组件、0313 Page及IAM／WeChat业务API经真实HTTP读取同三图／job／原件SHA。证据integration/worker264/RESULTS.json，SHA59611137…6102642；没有以该显式UUID入口冒充常驻单参入口。后者另由发布工具测试绑定真实完整基线。

## 发布方案与早期阻断记录

计划仅切API和塘图worker，保各自完整源／重复EnvironmentFiles／原配置字节并提供独立回退；其它18服务、Nginx／Web／0313客户端及数据库Schema保持。停worker须先证明完整claim在途数0、被本轮SHARE锁阻断的精确claim等待及PID／socket／backend身份。工具v1五个反例与v2旧源恢复依赖新candidate问题均已修；v3冻结5d262694…2eb49，独立34项整文件、原5反例加缺candidate恢复反例共6及单参本机PG通过，代码C0/H0/M0。实际08:21:48只读重采仅时间／snapshot不同，独立refresh链88e4d24e…1f3eab保留全部v3文件不变。临时stop-guard防止中途失证后默认11分钟强杀，不能失证就杀；在途或无法正证必须HOLD。

首次Linux `proof-only` 已真实执行一次短只读SHARE，不含stop／信号／配置写／模型。结果未在15秒内取得waiting-claim正证，按设计失败中止，没有stage或switch；release/pair-proof-only.json保留原失败。随后只读status证实119141／3559996和各原源仍active，markers空、guard不存在、在途空、旧UNKNOWN未变。正式工具／refresh独审报告已将deployment_gate保持HOLD_LINUX_POSITIVE_WAITING_CLAIM_PROOF_NOT_ESTABLISHED；本机PG与源码通过不能跨过该阻断。正在只读诊断真实worker query／锁／轮询行为，不加长时间猜测或重跑付费任务。

无锁现场旁证确认发布工具的拓扑假设不适用：相同worker DSN的主机127.0.0.1:35792连接，在PostgreSQL端显示172.19.0.1:43884→172.19.0.3:5432，地址、源端口均经代理／桥接转换。515次无锁观察也实际看到原worker持DB socket并按约10秒轮询，没有近期错误journal，不能称服务未轮询。仅放开IP不能证明后端归属，v3不得据此执行。正在评估不强杀、不取消SQL的优雅排空方案；原工具及HOLD证据不改。

## 实际优雅排空发布与验收

纯drain-v2工具及参数链独审C0/H0/M0，15定向与原独立反例通过；工具／shadow不发识别、不重排，合法并发请求允许按原授权自然完成，不以jobs／attempt差异推断实际billing。09:40实际stage通过：API279／worker264分别保留原完整基线，真实UID997的factory／worker shadow全过，v7四元组相同（cache_profile 5d3cc092…bd88）、0模型／claim／bind，18其它进程保持。两个旧源、完整配置与环境已保全。

09:41正式switch使旧worker119141标准退出0，API尚未重启、最终source dropin尚未写；工具在systemd真实`Job=''`上解析抛IndexError并进入HOLD。只读实际DTO＋原函数确定复现；原异常未被旧catch保存，不冒称读到原trace。实际API3559996／r1 active，worker0／inactive／dead，∞／noSIGKILL guard有效，旧UNKNOWN／attempt1及前后jobs账均不变。stage／switch／status回执已立即写两运维台账。当前没有实际模型调用。

独立drain-v3已修严格Job解析及显式continue：空／0代表无pending，缺失／非法拒绝；只从已排空检查点接续第二fence，保留原before.complete／switch.attempt／first-stop账。真实09:49:45 fresh checkpoint及32相关、原5反例、新7继续故障例独审通过，freeze89e80c7d…5ca54／continue260a7097…65521；未重放旧switch或改旧facts时间。

追加微信发起补测已通过：受控外部兑换后真实BUSINESS session以原微信业务UID发起，admin_id为空且公司最高资格true／0逐项覆盖；同原job由独立264实际重放授权并消费，attempt／transport1、6候选全待核对、0自动建塘，0313 Page／业务API与IAM后台读同图／job／SHA。证据8421d614…c2ef4及独审35d0397c…dd6b；真实微信手机、真实模型准确率不由合成场景冒称验收。

## 最终结果与明确限制

实际continue已PASS，API PID2113284使用`farm-20261116-pond-map-v7-api/platform/src`（279文件），worker PID2113468使用`farm-20261116-pond-map-v7-worker/platform/src`（264文件）。两者仍各自完整基线，仅覆盖冻结三文件；原30／3份EnvironmentFiles完整追加为31／4，临时guard清除，worker原11min／SendSIGKILL=yes恢复。原源／配置／环境保全可用，不执行Schema／回填或Web／mini修改。最终status再次确认两服务active、18其它身份完全相同；真实部署回执独审92d21d64…a700通过。执行和所有服务器改动均即时写两本既有运维台账。

永兴原图通过正常API只发一次新分析POST，新job`9e9c6bdf-3be9-4e85-9eac-f9e9c93dda92`为v7、SUCCEEDED／REVIEW_REQUIRED、attempt1，227候选全NEEDS_REVIEW，Root未执行正式塘／面积确认。旧v6 UNKNOWN／attempt1与原图SHA前后不变，没有第二模型调用或重排。实际响应1551076字节，raw SHA`d2fdbe1f475addd3dcfb7e627450ac139207df0f3d83c17d37ed774ab65c2978`，STARTED／TRANSPORT／VALIDATED／CLOSED齐全，partial／truncated／storage_failed均false。证据release/model-final.json、ARCHIVE-FINAL-READONLY.json。

后台原生浏览器已实际刷新同一永兴图，显示“识别完成／227待核对／0已关联塘”；选择171号看到24亩、部分分区未完整识别／质量待核对，管理组及原因未填时确认按钮禁用，未发送确认。截图integration/screenshots/production-after.jpg。0313 Page与微信业务发起、IAM后台真实HTTP同源合同已在独立PG测试；没有把该证据当微信实体手机或真实外部code交换验收。本次无需修改／重新上传小程序包。

实际文字抽查不是全图准确率：原封40样本中126的人工8亩基准错误，独立及Root原图局部复读均为2亩，已另存更正且不改封存JSON。更正后27项单条文字匹配、12项存在正确候选但重复、78号25亩漏识别；34号另有缺面积候选。65／66／181的框明显落在错误区域，另有13条无bbox。原图自身115号也有两处，不能按同号一律合并。全部保持人工核对；**识别链路恢复与部署通过，全图完整性、定位及端到端准确性未验收**，不得自动建塘或覆盖面积。独立质量报告8fb7f59a…cabb、原图／更正／详表全部保留，未为质量复核再次调用模型。

发布后90历史契约／已审指纹／数据hash与发布前一致，indexer PID3684381保持active。实际历史GET在新API启动后执行，原固定6h窗口48点保留；当前6h／24h仍0点，是发布前已存在的状态，不冒称恢复采集。Web r2d index1193fd7f…82a8与0313客户端未变。已向原“评估确权与物联网数据打通”会话交付两真实源／PID／三完整SHA／回执并释放窗口，后续只做本地／只读收尾。

自有本地API、Vite、两PG环境已按精确PID／容器／目录守卫停止，原数据与证据保留；清理28个生成cache目录17180359字节，未删原图、来源备份、响应或红绿记录。下一步由实际经营人员核对候选、漏号与重复／位置，微信真机另验；没有未经批准的批量业务数据回填。

实际切换前再次向原对话发精确三SHA、两个目标源和窗口，重新核现网。真实原图验证走一次正常授权v7新任务，原v6UNKNOWN不变；已有v7结果优先读取，未知POST只查原receipt，不重POST、不再调第二模型赌输出。工具两项M（异常出口旧job核对、错图模型绑定）已修并独审；DEPLOYED-READY和执行intent当前均未创建。

只有实际结果保存、双端读同份结果及原图人工核对后才能写对应层结论。SUCCEEDED、有候选、模型自报COMPLETE都不能当全图准确率或无遗漏证明；正式塘档案仍须人工确认。手机实体微信／定位或硬件数据恢复不由本轮合成测试冒称验收。
