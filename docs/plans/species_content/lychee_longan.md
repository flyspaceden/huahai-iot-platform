# 荔枝、龙眼病虫害内容与用药对照表（C1）

> **审查版快照，正式资料以 `src/huahai_iot_admin/data/` 为准，本文件不再维护。**（M1 已合并；合并时的修改和药名统一见 `docs/plans/SPECIES_PEST_CONTENT_TABLE_20261202.md`。）

- 资料文件：`docs/plans/species_content/lychee_longan.json`（形状按 task-C1-brief：`sources / entries / image_candidates / rejected`，条目和药按 shared-contract 约定 A）
- 核对日期：2026-12-02
- 条目：共 11 条，荔枝 9 条、龙眼 10 条（共通 8 条写成一条，`species` 写两个）
- 规矩：只用一手公开出处；每个数字都能在下表所列出处原文中找到；查不实的不列，记入第 6 节“未能核实”。

## 1 出处表

| id | 出处 | 网址 |
|---|---|---|
| fao-lychee-asia-ch7 | FAO RAP 2002/16《The Lychee Crop in Asia and the Pacific》第7章 Major Pests and Diseases | https://www.fao.org/4/AC681E/ac681e09.htm |
| fao-lychee-china | FAO RAP 2002/04《Lychee Production in the Asia-Pacific Region》第6章 Lychee Production in China | https://www.fao.org/4/AC684E/ac684e07.htm |
| fao-longan-asia | FAO RAP《Longan Production in Asia》§10.7 Pests and Diseases | https://www.fao.org/4/x6908e/x6908e0c.htm |
| natesc-lychee-2026 | 全国农业技术推广服务中心《2026年荔枝病虫害绿色防控技术方案》（广西农业农村厅网站转载，2026-03-30） | http://nynct.gxzf.gov.cn/xwdt/syjs/t27414151.shtml |
| moa-rz-2020-14 | 农业农村部农垦局 热作病虫害监测与防控简报2020年第14期 | https://nkj.moa.gov.cn/rzny/202009/t20200924_6353026.htm |
| moa-rz-2024-9 | 农业农村部农垦局 热作病虫害监测与防控简报2024年第9期 | http://www.nkj.moa.gov.cn/rzny/202409/t20240902_6461639.htm |
| moa-rz-2025-qs2 | 农业农村部农垦局《荔枝第二批秋梢虫情及防治建议》（2025-09-30） | https://nkj.moa.gov.cn/rzny/202509/t20250930_6477924.htm |
| moa-rz-2018-12 | 农业农村部农垦局 热作病虫害监测与防控简报2018年第12期（海南省农科院热带果树研究所专家措施） | https://www.nkj.moa.gov.cn/rzny/201904/t20190428_6247743.htm |
| gd-bcqb-2025-7 | 广东省农业有害生物预警防控中心 病虫情报2025年第7期 荔枝病虫发生预报（广东省农业农村厅网站） | https://dara.gd.gov.cn/sjfb/nqyj/content/post_4703445.html |
| gx-bcqb-2018-8 | 广西农业农村厅植保专栏 病虫情报第8期（2018-05-16） | http://nynct.gxzf.gov.cn/gxzb/jsfw_85099/bcqb/t5393091.shtml |
| gx-guigang-9 | 贵港市农作物病虫情报第9期（贵港市植保站，载广西农业农村厅网站） | http://nynct.gxzf.gov.cn/xwdt/gxlb/gg/t20388305.shtml |
| gx-yulin-10 | 玉林市植保站 病虫情报第10期（2025，载广西农业农村厅网站） | http://nynct.gxzf.gov.cn/xwdt/gxlb/yl/t21165248.shtml |
| gx-cangwu-2025 | 苍梧县农业农村局《切实抓好当前荔枝病虫害防控工作》（2025-05-23，载广西农业农村厅网站） | http://nynct.gxzf.gov.cn/xwdt/gxlb/wz/t21130150.shtml |
| gx-team-looper | 广西荔枝龙眼创新团队《荔枝龙眼秋梢期注意防治尺蠖》（广西农业农村厅植保专栏） | http://nynct.gxzf.gov.cn/gxzb/jsfw_85099/zbjs_88066/t7177523.shtml |
| gx-team-psyllid | 广西荔枝龙眼创新团队《龙眼角颊木虱防治建议有哪些》（广西农业农村厅农技知识库） | http://nynct.gxzf.gov.cn/hdjl/znwd/njzsk/t19930904.shtml |
| fj-bcfk-2021-5 | 福建省农业农村厅 病虫发生与防控《及时防治荔枝、龙眼病虫害(2021年第5期)》 | https://nynct.fujian.gov.cn/ztzl/bcfsyfk/202104/t20210419_5577905.htm |
| moa-gg-351 | 农业农村部公告第351号 附件1《全国农业植物检疫性有害生物名单》 | https://www.gov.cn/zhengce/zhengceku/2020-11/12/5560727/files/222121f9b8f94e9f8eb4c3fca98854d6.doc |
| icama-reg | 中国农药信息网 农药登记数据查询（作物/场所“荔枝”“龙眼”，模糊查询，不含已过有效期产品） | https://www.icama.cn/BasicdataSystem/pesticideRegistration/queryselect.do |
| icama-pdXXXX | 各登记证的标签页（登记证号见第 4 节） | https://www.icama.cn/BasicdataSystem/pesticideRegistration/tagview.do?pdno=登记证号 |

说明：贵港、玉林、苍梧三份是市、县植保部门发布、刊载在广西壮族自治区农业农村厅官网上的情报，按“省级农业部门公开资料”收；不另作县级出处扩展。

## 2 条目清单

| id | 名称 | 类别 | species | 登记药数（荔枝 / 龙眼） |
|---|---|---|---|---|
| litchi-downy-blight | 霜疫霉病 | OOMYCETE | 荔枝、龙眼 | 6 / 0 |
| litchi-anthracnose | 炭疽病 | FUNGUS | 荔枝、龙眼 | 6 / 1 |
| litchi-fruit-borer | 蒂蛀虫 | INSECT | 荔枝、龙眼 | 5 / 1 |
| litchi-stink-bug | 荔枝蝽 | INSECT | 荔枝、龙眼 | 4 / 0 |
| litchi-erinose-mite | 瘿螨（毛毡病） | MITE | 荔枝、龙眼 | 0 / 0 |
| litchi-looper | 尺蠖 | INSECT | 荔枝、龙眼 | 0 / 0 |
| litchi-leafroller | 卷叶蛾 | INSECT | 荔枝、龙眼 | 1 / 0 |
| litchi-leaf-gall-midge | 叶瘿蚊 | INSECT | 荔枝 | 0 |
| litchi-longicorn | 龟背天牛 | INSECT | 荔枝、龙眼 | 0 / 0 |
| longan-witches-broom | 鬼帚病（丛枝病） | VIRUS | 龙眼 | 0 |
| longan-psyllid | 角颊木虱 | INSECT | 龙眼 | 0 |

`species` 写两个的依据：霜疫霉病 FAO-ch7 §7.2.1“major disease in both lychee and longan”；炭疽病 gx-bcqb-2018-8“龙眼、荔枝炭疽病”；蒂蛀虫 FAO-ch7 §7.1.1“Both lychee and longan are affected”；荔枝蝽 FAO-ch7 §7.1.8“attack lychee and longan”；瘿螨 gx-guigang-9 第4条“主要为害荔枝、龙眼的新梢…”；尺蠖 gx-team-looper 标题与正文“尺蠖为害荔枝龙眼嫩叶和新梢”；卷叶蛾 FAO-ch7 §7.1.4“recorded in lychee, longan and rambutan in Thailand”；龟背天牛 FAO-ch7 §7.1.5“serious pest of lychee and longan in Guangdong”。

检疫性：逐项核对 moa-gg-351 附件1全部 31 项，无荔枝、龙眼本次条目对应的有害生物，所有条目均不加 `quarantine`。

## 3 知识字段 → 出处

### 霜疫霉病
- parts：fao-lychee-asia-ch7 §7.2.1（leaves, panicles, fruit…right up to harvest; panicles particularly susceptible）；fao-lychee-china（damages fruit, panicles and new shoots）
- period：gx-guigang-9 第1条“在花蕾期至成熟期均可发生”“桂味、香荔等品种果实着色期到成熟期病害加重流行”；gx-yulin-10“果实着色期遇多雨天气”
- conditions：§7.2.1（continuous wet weather and 22–25°C；over-winters in soil or old infected fruit；spread by wind, rain and insects）；fao-lychee-china（severe after successive rainy and overcast days）
- signs：fao-lychee-china（panicle rot and withering, watery brown spots…snowy mildew）；§7.2.1（immature fruit turn brown, white mildew）；fj-bcfk-2021-5 第4条“常引起大量落果和烂果”
- confirmation：gx-yulin-10 防控措施（一）“当树上或者地上出现典型霜状霉层病果时…须立即开展药剂防治”
- actions：natesc-lychee-2026（一）2“科学修剪…开天窗”、3“冬季清园”；gx-cangwu-2025 第1条（1）修剪、（2）雨后摇花；gx-yulin-10（二）排涝、肥水、高光效树形；§7.2.1 采后清除荫蔽、病、枯枝

### 炭疽病
- parts：fao-lychee-asia-ch7 §7.2.2（leaves and branches, flowers and flower stalks, fruit）
- period：gx-cangwu-2025（花期调查已发生）；gd-bcqb-2025-7（果期病果率）；§7.2.2“sometimes only becomes apparent after harvest”
- conditions：§7.2.2“Outbreaks are common after warm wet weather”；gx-yulin-10“降雨集中、强降雨过程频繁…利于…炭疽病”
- signs：§7.2.2（small round light grey areas / irregular brown marks at the tips；flowers and fruit much more obvious；fruit unmarketable）；fao-lychee-china（brown spots…browning on the leaf tip and edge and tree vigour decline）
- confirmation：§7.2.2 病斑特征与“may not always cause immediate disease”
- actions：gx-cangwu-2025 第1条（1）（2）；natesc-lychee-2026（一）3

### 蒂蛀虫
- parts：gx-cangwu-2025 第5条“以幼虫钻蛀新梢、花穗、果实”
- period：gx-guigang-9 第2条（4个世代及各代时段）；fao-lychee-asia-ch7 §7.1.1（eggs on the fruit any time after flowering, as well as on new leaves and shoots）
- conditions：gd-bcqb-2025-7 形势分析（早中迟熟品种混栽…利于辗转为害）；gx-yulin-10（降雨集中利于发生）、（二）落地果处理降低下一代基数
- signs：gx-cangwu-2025 第5条；fao-lychee-china（fruit drop, inflorescence and new shoot withering）
- confirmation：§7.1.1（eggs almost invisible to the naked eye）；gx-yulin-10（一）摇树惊蛾法与单株1头/2头指标；gd-bcqb-2025-7 落地果蛀果率调查
- actions：gx-yulin-10（二）清理落地果、（三）灯光驱避；natesc-lychee-2026（二）1 LED 白光灯参数、（一）1 合理布局；§7.1.1 nylon mesh bags；fao-lychee-china bagging

### 荔枝蝽
- parts：gx-guigang-9 第3条
- period：fao-lychee-asia-ch7 §7.1.8（one generation per year；over-winter mostly on lychee and longan；peak egg-laying March in Guangdong, continues to September）；fj-bcfk-2021-5 第1条（两个关键时期）
- conditions：§7.1.8（females attracted to trees with new flowers and shoots）；fj-bcfk-2021-5（暖冬利于越冬）；gx-bcqb-2018-8“龙眼发生重于荔枝”
- signs：§7.1.8（terminals killed, flowers and fruit fall；14 egg masses × about 14 eggs on the back of leaves）；gx-guigang-9 第3条
- confirmation：gd-bcqb-2025-7、fj-bcfk-2021-5 百梢虫量、卵块调查
- actions：natesc-lychee-2026（三）平腹小蜂释放参数；§7.1.8 卵寄生蜂

### 瘿螨（毛毡病）
- parts：gx-guigang-9 第4条
- period：fao-lychee-asia-ch7 §7.1.9（highest in summer and lowest in winter）；gx-guigang-9 第4条（4月下旬以后、5月中旬至6月下旬高峰）；moa-rz-2025-qs2（秋梢期以…荔枝瘿螨等为主）
- conditions：gx-guigang-9 第4条（老果园和失管果园）；§7.1.9（marcots, contact, workers, wind and bees）
- signs：§7.1.9（felt-like erineum…silver-white→light brown→dark reddish-brown→black；curl；terminals deformed）；gx-guigang-9 第4条（叶干枯凋落、幼果脱落、果面褐色斑块）
- confirmation：§7.1.9（0.13 mm, pinkish-white, four legs）
- actions：gx-cangwu-2025 第3条；moa-rz-2025-qs2 (2)；§7.1.9（Agistemus exsertus used in Guangdong, Guangxi and Fujian；check leaves over summer and autumn）

### 尺蠖
- parts、signs、confirmation（拟态）：gx-team-looper 第1–2段
- period：gx-team-looper“秋梢期是尺蠖为害的主要时期”；moa-rz-2020-14 第2段（5cm 嫩梢产卵）
- conditions：moa-rz-2020-14 第1段、moa-rz-2024-9 第1段（7、8月高温少雨）；moa-rz-2025-qs2（台风致秋梢老熟延长，有加重可能）
- confirmation（指标）：moa-rz-2024-9 措施4（70%新梢长至5~10 cm 且有明显虫口）
- actions：moa-rz-2024-9 措施1–2；moa-rz-2018-12 措施1、3（杀虫灯10亩/盏；糖醋酒1:1:1、离地1.5～2.0米、每亩10～15个、每2周补液）、4（原文“加强监测、及时施药”；本条是 NO_REGISTERED_DRUG，M1 合并时 actions 只保留“加强监测：新梢抽出1～2厘米起查虫”，不写带用药意味的“及时防治”；原文所列 Bt、核型多角体病毒等均未在荔枝、龙眼上登记，不写药名）

### 卷叶蛾
- parts：fao-lychee-asia-ch7 §7.1.4（In China, A. cyrtosema and H. coffearia also feed on leaves, flowers and fruit）；moa-rz-2020-14
- period、signs、confirmation：moa-rz-2020-14 第2段；moa-rz-2024-9
- conditions：moa-rz-2020-14 第1段（7、8月高温少雨）
- actions：moa-rz-2018-12 措施1、3；§7.1.4（rolled leaves…removed manually during light infestations）

### 叶瘿蚊
- 全部字段：fao-lychee-asia-ch7 §7.1.10（越冬、化蛹、3月起8代、喜潮湿郁闭、成行产卵、水渍点→褐色虫瘿→穿孔、monitoring is not effective）；gx-cangwu-2025 第4条（受害叶老化干枯；人工、农业防治措施）；moa-rz-2025-qs2（秋梢期兼有叶瘿蚊）

### 龟背天牛
- 全部字段：fao-lychee-asia-ch7 §7.1.5（一年一代、6–8月成虫、环剥10 mm 树皮、8月下旬孵化、1月蛀入木质部、蛀道60 cm、虫粪定位、铁丝钩杀）；natesc-lychee-2026（二）3 信息素诱杀天牛、（一）3 树干涂白；gx-yulin-10（三）杀虫灯诱杀天牛科

### 鬼帚病
- 全部字段：fao-longan-asia §10.7 witches' broom 段（丝状病毒；荔枝蝽、龙眼角颊木虱、瘿螨 Eriophyes dimocarpi、种子、接穗、菟丝子传播；症状；福建减产10–20%、严重超50%；无药可治；综合措施）；gx-guigang-9 第5条（角颊木虱可传播鬼帚病）

### 角颊木虱
- parts：gx-guigang-9 第5条；gx-team-psyllid 末段（花穗上基本没有为害）
- period：fj-bcfk-2021-5 第2条（4～6月与9～10月两个高峰）；gx-team-psyllid（2）春梢期（3—4月）
- conditions：gx-guigang-9 第5条
- signs：gx-guigang-9 第5条；fao-longan-asia §10.7
- confirmation：fj-bcfk-2021-5 第2条（新梢抽发3～5厘米时）
- actions：gx-team-psyllid（1）农业防治；末段“仅重点为害嫩梢嫩叶，花穗上基本没有为害”（改写为监测重点，不写用药）

## 4 登记药物对照表（中国农药信息网，2026-12-02 查询）

取药口径：只列登记作物点名“荔枝/荔枝树/龙眼/龙眼树”、防治对象对得上的当前有效登记（查询不含过期产品，本批最早有效期至 2027-02-16）。GB/T 8321 原文未能取得（见第 6 节），用量、安全间隔期、每季最多次数一律取一个登记标签原文，`notes` 末尾已加“不同产品标签有差别，以所购产品标签为准。”。超过 6 种时按“全国农技中心方案 / 省级情报点名 → 生物农药（本批无）→ 低毒”取前 6。

| 条目 | 药（有效成分+含量剂型） | 品种 | 登记证号 | 登记作物 / 防治对象 | 用量 | 安全间隔期 | 每季最多 | 标签原文位置 |
|---|---|---|---|---|---|---|---|---|
| 霜疫霉病 | 80%代森锰锌可湿性粉剂 | 荔枝 | PD20060161 | 荔枝树 / 霜疫霉病 | 400-600倍液 | 10天 | 3次 | 使用技术要求2“在荔枝树上的安全间隔期为10天，每季作物最多使用3次” |
| 霜疫霉病 | 250克/升嘧菌酯悬浮剂 | 荔枝 | PD20160585 | 荔枝树 / 霜疫霉病 | 1250-1667倍液 | 15天 | 3次 | 使用技术要求3“荔枝树安全间隔期15天，每季最多施药3次” |
| 霜疫霉病 | 280克/升氟噻唑·双炔酰悬浮剂 | 荔枝 | PD20242044 | 荔枝树 / 霜疫霉病 | 2000-2500倍液 | 7天 | 2次 | 使用技术要求7 |
| 霜疫霉病 | 60%唑醚·代森联水分散粒剂 | 荔枝 | PD20161565 | 荔枝树 / 霜疫霉病 | 1000-2000倍液 | 14天 | 3次 | 使用技术要求4 |
| 霜疫霉病 | 33.5%喹啉铜悬浮剂 | 荔枝 | PD20160823 | 荔枝树 / 霜疫霉病 | 1000-1500倍液 | 14天 | 3次 | 使用技术要求1、4 |
| 霜疫霉病 | 23.4%双炔酰菌胺悬浮剂 | 荔枝 | PD20102139 | 荔枝树 / 霜疫霉病 | 1000-2000倍液 | 3天 | 3次 | 使用技术要求7 |
| 炭疽病 | 25%咪鲜胺乳油 | 荔枝 | PD20080001 | 荔枝 / 炭疽病 | 1000-1200倍液 | 21天 | 3次 | 使用技术要求12“最大施药次数为3次。安全间隔期21天” |
| 炭疽病 | 25%咪鲜胺乳油 | 龙眼 | PD20080001 | 龙眼 / 炭疽病 | 1000-1200倍液 | 14天 | 3次 | 使用技术要求11“最大施药次数为3次。安全间隔期14天” |
| 炭疽病 | 400克/升氯氟醚·吡唑酯悬浮剂 | 荔枝 | PD20220035 | 荔枝树 / 炭疽病 | 1500-3000倍液 | 21天 | 3次 | 使用技术要求11 |
| 炭疽病 | 325克/升苯甲·嘧菌酯悬浮剂 | 荔枝 | PD20150707 | 荔枝树 / 炭疽病 | 1500-2000倍液 | 21天 | 3次 | 使用技术要求21 |
| 炭疽病 | 40%腈菌唑可湿性粉剂 | 荔枝 | PD20070199 | 荔枝树 / 炭疽病 | 4000-6000倍液 | 7天 | 3次 | 使用技术要求5；注意事项5 |
| 炭疽病 | 10%苯醚甲环唑水分散粒剂 | 荔枝 | PD20070061 | 荔枝树 / 炭疽病 | 650-1000倍液 | 3天 | 3次 | 使用技术要求13 |
| 炭疽病 | 40%苯甲·吡唑酯微乳剂 | 荔枝 | PD20230726 | 荔枝树 / 炭疽病 | 2000-4000倍液 | 21天 | 3次 | 使用技术要求3“在柑橘树、荔枝树上使用的安全间隔期均为21天，每个作物周期的最多使用次数均为3次”、4（先做小范围安全性验证试验） |
| 蒂蛀虫 | 5%甲氨基阿维菌素苯甲酸盐微乳剂 | 荔枝 | PD20120299 | 荔枝树 / 蒂蛀虫 | 2250-2850倍液 | 7天 | 1次 | 使用技术要求6、9（先在荔枝树上做小范围作物安全性试验） |
| 蒂蛀虫 | 200克/升氯虫苯甲酰胺悬浮剂 | 荔枝 | PD20100677 | 荔枝树 / 蒂蛀虫 | 3000-6000倍液 | 10天 | 1次 | 使用技术要求（荔枝树蒂蛀虫段）及3 |
| 蒂蛀虫 | 35%氯虫苯甲酰胺水分散粒剂 | 龙眼 | PD20172200 | 龙眼树 / 蒂蛀虫 | 5000-9000倍液 | 14天 | 2次 | 使用技术要求4、8 |
| 蒂蛀虫 | 40%除虫脲悬浮剂 | 荔枝 | PD20161555 | 荔枝树 / 蒂蛀虫 | 3000-4000倍液 | 10天 | 3次 | 使用技术要求2；注意事项1 |
| 蒂蛀虫 | 8%高效氯氰菊酯·虱螨脲乳油 | 荔枝 | PD20200195 | 荔枝 / 蒂蛀虫 | 1000-1300倍 | 14天 | 2次 | 使用技术要求1、3 |
| 蒂蛀虫 | 200克/升四唑虫酰胺悬浮剂 | 荔枝 | PD20220191 | 荔枝树 / 蒂蛀虫 | 3000-5000倍液 | 10天 | 2次 | 使用技术要求（荔枝段）及3 |
| 荔枝蝽 | 25克/升高效氯氟氰菊酯乳油 | 荔枝 | PD20094420 | 荔枝树 / 蝽蟓 | 2000-4000倍液 | 14天 | 2次 | 使用技术要求8 |
| 荔枝蝽 | 25克/升溴氰菊酯乳油 | 荔枝 | PD1-85 | 荔枝树 / 蝽蟓 | 3000-5000倍液 | 28天 | 3次 | 使用技术要求4“柑橘树和荔枝树28天”、5“其它作物3次”（荔枝树不在列举的例外作物中） |
| 荔枝蝽 | 50克/升顺式氯氰菊酯乳油 | 荔枝 | PD20040208 | 荔枝树 / 蝽蟓 | 2000-2500倍液 | 14天 | 3次 | 使用技术要求1、3 |
| 荔枝蝽 | 16%氯氰·马拉松乳油 | 荔枝 | PD20092984 | 荔枝树 / 蝽蟓 | 1500-2000倍液 | 14天 | 3次 | 使用技术要求2；注意事项1 |
| 卷叶蛾 | 22%高氯·辛硫磷乳油 | 荔枝 | PD20090437 | 荔枝树 / 卷叶虫 | 1500-2000倍液 | 14天 | 2次 | 使用技术要求1；注意事项1 |

所有药 `type` 均为 CHEMICAL，`group_basis` 均为空串（全部点名登记）。

- 同一登记证在荔枝、龙眼上安全间隔期不同的（25%咪鲜胺乳油 PD20080001），拆成两条药记录，各自 `species` 只写一个品种，选哪个品种只看到对应数字。拆分后炭疽病条目按有效成分计 6 种（荔枝 6 条记录，龙眼 1 条记录）。
- 溴氰菊酯有 3 个荔枝蝽蟓有效登记，标签安全间隔期分别为 PD1-85 和 PD20080883 的 28 天、PD20095031 的 9 天；从严取最长的 28 天，选 PD1-85 并照其标签原文填写。
- 卷叶蛾条目对应登记防治对象“卷叶虫”：登记库荔枝树上只有“卷叶虫”这一写法，没有“卷叶蛾”；全国农技中心方案（natesc-lychee-2026（四）2）“防治卷叶虫，可用高氯·辛硫磷”与农垦局简报（moa-rz-2020-14）“荔枝卷叶蛾…幼虫咬食嫩梢嫩叶”指同一类害虫（卷叶蛾的幼虫），FAO ch7 §7.1.4 标题 Leafrollers 亦指卷叶蛾幼虫；`target` 照登记原文写“卷叶虫”。

### 4.1 登记库全量快照（未列的有效登记）

- 荔枝 霜疫霉病：86 个有效登记、32 种产品组合（另有 70%代森锰锌、唑醚·氰霜唑、霜脲·锰锌、精甲霜·锰锌、精甲霜灵·氧化亚铜、春雷·王铜、甲霜·氧亚铜、氧化亚铜、嘧菌·百菌清、烯酰·氰霜唑、王铜、氰霜唑、乙铝·代森锌、烯酰·唑嘧菌、氟吗·乙铝、烯酰·吡唑酯、甲霜·福美双、噁酮·氟噻唑、乙铝·氟吡胺、烯酰·咪鲜胺、噁酮·烯酰、甲霜·锰锌、丙森锌等），超 6 种未列。
- 荔枝 炭疽病：12 个有效登记；先取全国农技中心方案或广东情报点名的 5 种，再按“生物（无）→低毒”补 1 种 40%苯甲·吡唑酯微乳剂（低毒，在剩余低毒的苯甲·吡唑酯、多·锰锌、咪锰·多菌灵中选标签点明荔枝树安全间隔期与次数的一个）；未列 62%多·锰锌、20%咪锰·多菌灵、40%唑醚·咪鲜胺（中等毒），超 6 种。
- 荔枝 蒂蛀虫：77 个有效登记；未列甲维盐其他含量、5%氯虫苯甲酰胺、高效氯氟氰菊酯、氯氟·虱螨脲、甲维·除虫脲、除虫脲·氯虫苯甲酰胺、氯虫苯·虱螨脲、阿维·氯苯酰（标签毒性“低毒(原药高毒)”）、20%联苯·除虫脲、顺式氯氰菊酯等（超 6 种）。
- 荔枝 蝽蟓：18 个有效登记；**80%敌百虫可溶粉剂（PD85162-2）标签未载明荔枝安全间隔期和每季次数，未列**。
- 荔枝 卷叶虫：2 个有效登记（PD20090437 与 PD20091628，后者农药名称写作“高氯·辛乳油”，标签只写“安全间隔期21天，每季最多施用2次”未点作物，取前者）。
- 龙眼：全部 6 个有效登记中，病虫害相关只有 25%咪鲜胺乳油（炭疽病）、35%氯虫苯甲酰胺水分散粒剂（蒂蛀虫）、两个氯氰·毒死蜱（蒂蛀虫，排除，见下）；其余为赤霉酸类调节生长。
- 瘿螨、尺蠖、叶瘿蚊、龟背天牛、鬼帚病、角颊木虱：在“荔枝”“龙眼”登记下均无对应防治对象，记 `NO_REGISTERED_DRUG`。

### 4.2 按规矩排除的药

- **限用（禁限用名录在部分范围禁用）**：含毒死蜱的全部产品（40%/45%毒死蜱乳油，氯氰·毒死蜱多种含量，高氯·毒死蜱）、含三唑磷的高氯·三唑磷——不论荔枝还是龙眼一律不列。
- **按大类“果树”登记的**：登记库精确查询作物“果树”有 158 个有效登记（如马拉硫磷“果树 蝽蟓”、杀螟硫磷“果树 卷叶蛾”、多菌灵“果树 病害”），但未查到把荔枝、龙眼归入“果树”这一登记作物的官方作物分类依据，按规矩不列，也不写 `group_basis`。

## 5 图片候选（只登记、未下载）

| 条目 | 文件页 | 作者 | 授权 |
|---|---|---|---|
| 荔枝蝽 | https://commons.wikimedia.org/wiki/File:Tessaratoma_papillosa_adult.jpg | Charles Lam | CC BY-SA 2.0 |
| 荔枝蝽 | https://commons.wikimedia.org/wiki/File:Lychee_Stink_Bug_Nymph_(Tessaratoma_papillosa)_(5780334127).jpg | Thomas Brown | CC BY 2.0 |
| 瘿螨 | https://commons.wikimedia.org/wiki/File:Starr-090421-6246-Litchi_chinensis-leaves_with_lychee_erinose_mite-Pukalani-Maui_(41353157841).jpg | Forest and Kim Starr | CC BY 3.0 US |
| 瘿螨 | https://commons.wikimedia.org/wiki/File:Starr-180406-0777-Litchi_chinensis-leaves_with_erinose_mite-DOFAW_Arboretum_Hilo-Hawaii_(26498177947).jpg | Forest and Kim Starr | CC BY 3.0 US |
| 龟背天牛 | https://commons.wikimedia.org/wiki/File:Aristobia_testudo_(from_projects.biodiversity.be)_ID-707.jpg | Noël Mal | CC BY-SA 4.0（可能为标本照） |

其余 8 条（霜疫霉病、炭疽病、蒂蛀虫、尺蠖、卷叶蛾、叶瘿蚊、鬼帚病、角颊木虱）在 Wikimedia Commons 未找到授权明确、物种对得上的真实照片，图片待补。Commons 检索中途被限流，部分关键词未能搜完。

## 6 未能核实

- **GB/T 8321（农药合理使用准则）**：未取得可检索原文，未能核对其中是否有荔枝、龙眼条款；用量、间隔期全部改用登记标签原文。
- **NY/T 1478-2013《热带作物主要病虫害防治技术规程 荔枝》、NY/T 1479《龙眼病虫害防治技术规范》**：无免费公开全文（只查到付费销售页和团体标准的引用），未使用。
- 80%敌百虫可溶粉剂（荔枝树 蝽蟓）：标签无荔枝安全间隔期和每季次数，未列。
- “果树”大类登记能否用于荔枝、龙眼：无官方作物分类依据，未列。
- 广西农业农村厅“龙眼白蛾蜡蝉”两篇专文、从化市“荔枝秋梢主要病虫发生与防治”（广东农业农村厅）、广西“龙眼夏季管理工作建议”页面均已 404。
- 惠农网“荔枝叶瘿蚊该如何防治”虽刊载于广西农业农村厅农技知识库，原出处为商业网站，且推荐 40%氧化乐果（限用），未采用。
- 广西农技知识库“荔枝花穗期，这‘蝽货’为害最重！”页面未标明来源单位，未采用。

## 7 rejected

| 候选 | 原因 |
|---|---|
| 酸腐病（荔枝） | 部、省级和 FAO 资料均未列为主要病害；登记库无对应防治对象 |
| 藻斑病（荔枝） | 只有 FAO ch7 §7.2.4 提到在澳大利亚偶发，国内权威资料未列为主要病害 |
| 叶斑病（龙眼） | 未找到部、省级或 FAO 公开描述 |
| 白蛾蜡蝉（龙眼） | 广西两篇专文已 404，只剩 2018 年第8期情报一句发生程度，症状与防治无法核实 |
| 亥麦蛾（龙眼） | 未找到任何一手出处 |

## 8 修复第 1 轮（2026-12-02，按 task-C1-review.md）

- 炭疽病荔枝端补到 6 种：加 40%苯甲·吡唑酯微乳剂（PD20230726，低毒）。
- 25%咪鲜胺乳油拆成荔枝、龙眼两条记录，安全间隔期分别为 21 天、14 天。
- 溴氰菊酯改用安全间隔期最长的 PD1-85（28 天，每季 3 次）。
- 甲维盐 notes 补标签第 9 条“先在荔枝树上开展小范围的作物安全性试验”。
- 尺蠖、卷叶蛾 actions 删去未在荔枝、龙眼上登记的 Bt、核型多角体病毒等药名；角颊木虱 actions 不再写用药。
- 尺蠖、卷叶蛾、叶瘿蚊 conditions 删去原文没写成发生条件的“新梢抽发不整齐”（抽梢整齐只作为措施保留在 actions）。
- 补写登记对象“卷叶虫”与条目“卷叶蛾”的对应依据（第 4 节）。
- “果树”大类登记仍不列，交用户决定。
