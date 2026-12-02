# 罗非鱼病害内容与用药对照表（逐格带出处）

> **审查版快照，正式资料以 `src/huahai_iot_admin/data/` 为准，本文件不再维护。**（M1 已合并；合并时的修改和药名统一见 `docs/plans/SPECIES_PEST_CONTENT_TABLE_20261202.md`。）

> 2026-12-02 整理。Task C4 交付物，配套 `tilapia.json`（条目按数据约定 B），已由 M1 合并写入（version `2026.12.02-t1`） `src/huahai_iot_admin/data/tilapia_disease_knowledge.json`。
> 口径（用户定）：适用鱼种从宽——原文适用对象是统称（“鱼”“淡水鱼”“淡水养殖鱼类”“水产养殖动物”）或带“等”的列举都算可用于罗非鱼；原文写明禁用、慎用且罗非鱼落在其中的不留。引用条目只从病原库该条已有的药里挑，不加新药。新写条目按病名收药：明白纸 / 兽药质量标准主治写了该病名才列，字段照原文，含休药期。
> 罗非鱼是食用鱼，**休药期保留**（与锦鲤库相反）。本表只是参考资料整理，不构成诊疗处方。

## 0 本轮核对过的一手原文

| 内容 | 怎么核对 |
|---|---|
| 水产养殖用药明白纸2026年1、2、3号（moa-mbz-2026） | 重新取得附件 PDF，sha256 `f186ae99…b645b494`，与病原库登记一致；用 pdftotext 读出第2–3页（2号）表格，核对了本表用到的每味药的“适用对象”和“休药期”列（序号 5、69、70、72、75、77、79、80、81、86、87、90、93、101、105、118、127–134） |
| 新写条目 16 味药的说明书 / 标准原文（ivdc 国家兽药基础数据库） | 逐份取得 PDF：2017 版说明书范本和两份兽药国家标准用文字层核对【主治】【用法与用量】【不良反应】；三份《中国兽药典》2020 年版说明书（大黄末、大黄芩鱼散、穿梅三黄散）文字层是乱码，改为渲染成图片逐字核对。**15 份原文没有【休药期】一项；恩诺沙星粉（水产用）的标准原文（vstd-enrofloxacin）有【休药期】“500 度日”，与明白纸2号序号5一致**（M1 更正：原写“16 份原文都没有”有误） |
| 农业农村部公告第573号 | 官网原文：二类“鱼类病”11 种含“传染性脾肾坏死病”“淡水鱼细菌性败血症”；三类“鱼类病”11 种含“鱼爱德华氏菌病、链球菌病、小瓜虫病、三代虫病、指环虫病”；“罗非鱼湖病毒病”不在名录中 |
| FAO 尼罗罗非鱼养殖概况（2009，中英文版） | 直接取页面原文，读“病害和控制措施”表全文 |
| FAO CIFA 技术文件 31（Paperna 1996）第3章、第5章 | 直接取页面原文，读 §3.1.1 Streptococcosis 全节、第5章 Chilodonella / trichodinids 相关各句 |
| WOAH 疫病卡：TiLV（2022-09-18 更新）、Megalocytivirus pagrus1（2026-03-05 更新） | 取 PDF，用 pdftotext 读全文 |

## 1 条目清单（12 条）

| 序 | id | 名称 | 分类 | 方式 | 罗非鱼会得的出处 | 上报 |
|---|---|---|---|---|---|---|
| 1 | aeromonas | 嗜水气单胞菌 | bacteria | 引用 | tilapia-fao-casip-2009 病害表“气单胞菌败血病(MAS)／嗜水性气单胞菌和相关种类” | 二类（淡水鱼细菌性败血症）→ `reportable` |
| 2 | edwardsiella | 爱德华氏菌 | bacteria | 引用 | tilapia-fao-casip-2009 病害表“爱德华菌病／迟缓爱德华菌” | 三类（鱼爱德华氏菌病），写在 `tilapia_note` |
| 3 | streptococcus | 链球菌 | bacteria | 引用 | tilapia-fao-casip-2009 病害表“链球菌病／链球菌和肠球菌”；tilapia-fao-v9551e-bact §3.1.1“In Israel, Streptococcosis affects Oreochromis spp.” | 三类（链球菌病），写在 `tilapia_note` |
| 4 | ich | 小瓜虫 | parasite | 引用 | tilapia-fao-casip-2009 病害表“纤毛虫病／多子小瓜虫；车轮虫等” | 三类，写在 `tilapia_note` |
| 5 | trichodina | 车轮虫 | parasite | 引用 | 同上；tilapia-fao-v9551e-protozoa“particularly common in juvenile cichlids and carp” | 不在名录 |
| 6 | chilodonella | 斜管虫 | parasite | 引用 | tilapia-fao-v9551e-protozoa Epizootiology：“Heavy infections by skin and gill protozoa, predominantly of Chilodonella spp., … are a frequent occurrence in overwintering stocks of cultured tilapia hybrids” | 不在名录 |
| 7 | dactylogyrus | 指环虫 | parasite | 引用 | tilapia-fao-casip-2009 病害表“单殖吸虫／指环虫”（英文版 Dactylogyrus spp.） | 三类，写在 `tilapia_note` |
| 8 | gyrodactylus | 三代虫 | parasite | 引用 | tilapia-fao-casip-2009 英文版病害表“Monogenetic trematodes／Dactylogyrus spp.; Gyrodactylus spp.” | 三类，写在 `tilapia_note` |
| 9 | tilv | 罗非鱼湖病毒病 | virus | 新写 | tilapia-woah-tilv-card §3.1 | 不在第573号名录 → 不加 `reportable` |
| 10 | isknv | 传染性脾肾坏死病 | virus | 新写 | tilapia-woah-mpagrus1-card §3.1“Nile tilapia (Oreochromis niloticus)” | **二类** → `reportable` |
| 11 | columnaris | 柱状黄杆菌病（烂鳃病） | bacteria | 新写 | tilapia-fao-casip-2009 病害表“柱状菌病／柱状黄杆菌” | 不在名录 |
| 12 | saprolegnia | 水霉病 | fungus | 新写 | tilapia-fao-casip-2009 病害表“水霉病／水霉”（英文版 Saprolegnia parasitica） | 不在名录 |

**不上（`rejected`）：** 弗朗西斯菌病——未找到 WOAH、FAO 技术文件、国标行标或农业农村部出处；检索到的只有期刊论文、学位论文和 FAO 会议演示稿（演示稿不是技术文件）。也不在第573号名录，明白纸2号无主治点名该病的药。

**其他说明：**
- 中文版 FAO 表把英文 “Dactylogyrus spp.; Gyrodactylus spp.” 译成“指环虫；单殖吸虫”，三代虫按英文版定。
- FAO 病害表的“措施”列（高锰酸钾、硫酸铜、福尔马林、土霉素、红霉素等）**全部不采用**，FAO 原文也声明列入该表不代表推荐；用药只按国内批准口径。
- 明白纸2号序号115“黄芪多糖粉”（C1998）适用对象点名“草鱼、罗非鱼、斑点叉尾鮰、中华鳖、南美白对虾”，但它不是上述任何条目病原库里已有的药，新写条目里也没有按病名核到它，本轮不列。

## 2 引用条目：逐味药的原文适用对象与判断

适用对象原文 = 病原库 `applies_to`（即明白纸2号原文，已与本轮 PDF 对过）。`列` 的药名与 `pathogen_knowledge.json` 逐字一致，写进 `tilapia.json` 该条的 `drugs`。

| 条目 | 药名 | 适用对象原文 | 列 / 不列 | 判断 |
|---|---|---|---|---|
| aeromonas | 嗜水气单胞菌败血症灭活疫苗 | 淡水鱼类特别是鲤科鱼 | 列 | 统称“淡水鱼类”（“特别是鲤科鱼”只是强调） |
| aeromonas | 盐酸多西环素粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 复方磺胺二甲嘧啶粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 硫酸新霉素粉（水产用） | 鱼、虾、河蟹 | 列 | 统称“鱼” |
| aeromonas | 磺胺间甲氧嘧啶钠粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 复方磺胺嘧啶粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 复方磺胺甲噁唑粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 氟甲喹粉 | 鱼 | 列 | 统称“鱼” |
| aeromonas | 锦心口服液 | 淡水鱼 | 列 | 统称“淡水鱼” |
| aeromonas | 地锦草末 | 鱼 | 列 | 统称“鱼” |
| aeromonas | 溴氯海因粉（水产用） | 鱼、虾、蟹、鳖、贝、蛙等水产养殖动物 | 列 | 带“等”的统称“水产养殖动物” |
| aeromonas | 聚维酮碘溶液（水产用） | 水产养殖动物（冷水鱼慎用） | 列 | 统称“水产养殖动物”；“冷水鱼慎用”不涉及罗非鱼（FAO：罗非鱼为热带鱼，喜好水温 31–36℃） |
| aeromonas | 高碘酸钠溶液（水产用） | 鱼、虾、蟹等水产养殖动物（软体动物、鲑等冷水性鱼类慎用） | 列 | 带“等”的统称；慎用对象为软体动物、鲑等冷水性鱼类，不涉及罗非鱼 |
| aeromonas | 浓戊二醛溶液（水产用） | 水产养殖动物 | 列 | 统称“水产养殖动物” |
| aeromonas | 稀戊二醛溶液（水产用） | 水产养殖动物 | 列 | 统称“水产养殖动物” |
| aeromonas | 含氯石灰（水产用） | 水产养殖动物（苗种慎用） | 列 | 统称“水产养殖动物”；“苗种慎用”是生长阶段限制，罗非鱼苗种同样慎用 |
| edwardsiella | 大菱鲆迟钝爱德华氏菌活疫苗（EIBAV1株） | 仅用于接种健康大菱鲆 | 不列 | 原文仅用于接种健康大菱鲆 |
| edwardsiella | 牙鲆鱼溶藻弧菌、鳗弧菌、迟缓爱德华菌病多联抗独特型抗体疫苗 | 仅用于接种健康牙鲆 | 不列 | 原文仅用于接种健康牙鲆 |
| edwardsiella | 恩诺沙星粉（水产用） | 水产养殖动物 | 列 | 统称“水产养殖动物” |
| edwardsiella | 盐酸多西环素粉（水产用） | 鱼 | 列 | 统称“鱼” |
| edwardsiella | 硫酸新霉素粉（水产用） | 鱼、虾、河蟹 | 列 | 统称“鱼” |
| edwardsiella | 磺胺间甲氧嘧啶钠粉（水产用） | 鱼 | 列 | 统称“鱼” |
| edwardsiella | 溴氯海因粉（水产用） | 鱼、虾、蟹、鳖、贝、蛙等水产养殖动物 | 列 | 带“等”的统称“水产养殖动物” |
| edwardsiella | 聚维酮碘溶液（水产用） | 水产养殖动物（冷水鱼慎用） | 列 | 统称“水产养殖动物”；“冷水鱼慎用”不涉及罗非鱼（FAO：罗非鱼为热带鱼，喜好水温 31–36℃） |
| edwardsiella | 高碘酸钠溶液（水产用） | 鱼、虾、蟹等水产养殖动物（软体动物、鲑等冷水性鱼类慎用） | 列 | 带“等”的统称；慎用对象为软体动物、鲑等冷水性鱼类，不涉及罗非鱼 |
| edwardsiella | 浓戊二醛溶液（水产用） | 水产养殖动物 | 列 | 统称“水产养殖动物” |
| edwardsiella | 稀戊二醛溶液（水产用） | 水产养殖动物 | 列 | 统称“水产养殖动物” |
| edwardsiella | 含氯石灰（水产用） | 水产养殖动物（苗种慎用） | 列 | 统称“水产养殖动物”；“苗种慎用”是生长阶段限制，罗非鱼苗种同样慎用 |
| streptococcus | （病原库此条无药） | — | — | — |
| ich | （病原库此条无药） | — | — | — |
| trichodina | 硫酸铜硫酸亚铁粉（水产用） | 草鱼、鲢、鳙、鲫、鲤、鲈、桂花鱼、鳗鲡、胡子鲇（鲟、鲂、长吻鮠等鱼慎用） | 不列 | 只点名九种鱼、没有“等”，未列罗非鱼 |
| trichodina | 苦参末 | 鱼 | 列 | 统称“鱼” |
| trichodina | 雷丸槟榔散 | 鱼 | 列 | 统称“鱼” |
| trichodina | 复方甲苯咪唑粉 | 鳗鲡（日本鳗鲡等特种养殖动物慎用） | 不列 | 只点名鳗鲡 |
| chilodonella | 硫酸铜硫酸亚铁粉（水产用） | 草鱼、鲢、鳙、鲫、鲤、鲈、桂花鱼、鳗鲡、胡子鲇（鲟、鲂、长吻鮠等鱼慎用） | 不列 | 只点名九种鱼、没有“等”，未列罗非鱼 |
| dactylogyrus | 甲苯咪唑溶液（水产用） | 青鱼、草鱼、鲢、鳙、鳜、欧洲鳗鲡、美洲鳗鲡（斑点叉尾鮰、大口鲇禁用，特殊养殖品种慎用） | 不列 | 只点名七种鱼、没有“等”，未列罗非鱼 |
| dactylogyrus | 复方甲苯咪唑粉 | 鳗鲡（日本鳗鲡等特种养殖动物慎用） | 不列 | 只点名鳗鲡 |
| dactylogyrus | 阿苯达唑粉（水产用） | 鱼 | 列 | 统称“鱼” |
| dactylogyrus | 苦参末 | 鱼 | 列 | 统称“鱼” |
| dactylogyrus | 辛硫磷溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲤、鲫和鳊等鱼（虾、蟹、无鳞鱼、淡水白鲳和鳜禁用，鲌、鲴和鲷慎用） | 不列 | 带“等鱼”可涵盖；但原文“鲌、鲴和鲷慎用”，罗非鱼俗称“台湾鲷”“潮鲷”，是否落在“鲷”里原文没写明，从严不列（待用户定） |
| dactylogyrus | 敌百虫溶液（水产用） | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 不列 | 统称“淡水养殖鱼类”可涵盖；但原文“特种水产动物慎用”，罗非鱼是否算特种水产动物原文没有界定，从严不列（待用户定） |
| dactylogyrus | 精制敌百虫粉（水产用） | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 不列 | 同敌百虫溶液，从严不列（待用户定） |
| dactylogyrus | 氰戊菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 列 | 带“等鱼类”的列举；“鱼苗禁用”是生长阶段限制，罗非鱼鱼苗同样禁用 |
| dactylogyrus | 溴氰菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 列 | 带“等鱼类”的列举；“鱼苗禁用”是生长阶段限制，罗非鱼鱼苗同样禁用 |
| dactylogyrus | 高效氯氰菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲤、鲫、鳊等鱼（虾、蟹和鱼苗禁用） | 列 | 带“等鱼”的列举；“鱼苗禁用”是生长阶段限制，罗非鱼鱼苗同样禁用 |
| gyrodactylus | 甲苯咪唑溶液（水产用） | 青鱼、草鱼、鲢、鳙、鳜、欧洲鳗鲡、美洲鳗鲡（斑点叉尾鮰、大口鲇禁用，特殊养殖品种慎用） | 不列 | 只点名七种鱼、没有“等”，未列罗非鱼 |
| gyrodactylus | 复方甲苯咪唑粉 | 鳗鲡（日本鳗鲡等特种养殖动物慎用） | 不列 | 只点名鳗鲡 |
| gyrodactylus | 阿苯达唑粉（水产用） | 鱼 | 列 | 统称“鱼” |
| gyrodactylus | 苦参末 | 鱼 | 列 | 统称“鱼” |
| gyrodactylus | 辛硫磷溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲤、鲫和鳊等鱼（虾、蟹、无鳞鱼、淡水白鲳和鳜禁用，鲌、鲴和鲷慎用） | 不列 | 带“等鱼”可涵盖；但原文“鲌、鲴和鲷慎用”，罗非鱼俗称“台湾鲷”“潮鲷”，是否落在“鲷”里原文没写明，从严不列（待用户定） |
| gyrodactylus | 敌百虫溶液（水产用） | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 不列 | 统称“淡水养殖鱼类”可涵盖；但原文“特种水产动物慎用”，罗非鱼是否算特种水产动物原文没有界定，从严不列（待用户定） |
| gyrodactylus | 精制敌百虫粉（水产用） | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 不列 | 同敌百虫溶液，从严不列（待用户定） |
| gyrodactylus | 氰戊菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 列 | 带“等鱼类”的列举；“鱼苗禁用”是生长阶段限制，罗非鱼鱼苗同样禁用 |
| gyrodactylus | 溴氰菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 列 | 带“等鱼类”的列举；“鱼苗禁用”是生长阶段限制，罗非鱼鱼苗同样禁用 |
| gyrodactylus | 高效氯氰菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲤、鲫、鳊等鱼（虾、蟹和鱼苗禁用） | 列 | 带“等鱼”的列举；“鱼苗禁用”是生长阶段限制，罗非鱼鱼苗同样禁用 |

计数：列 38 行（aeromonas 16、edwardsiella 10、trichodina 2、dactylogyrus 5、gyrodactylus 5），不列 15 行；streptococcus、ich 病原库本来无药；chilodonella 唯一的药不列，状态改为 `NO_APPROVED_DRUG`。

## 3 引用条目：处置、说明、用药状态

预防句沿用病原库已核对的原句：P1“五个不用”（明白纸1号第1页）；P2“按说明书用药、做好用药记录、遵守休药期”（明白纸2号说明第6条，本轮 PDF 已对）；P3 处方药（2号说明第7条）；P5 正规兽药与追溯码（3号第4页）。罗非鱼是食用鱼，有药的条目都加 P2。

| id | status | summary 要点 | tilapia_note 出处 | treatment.basis |
|---|---|---|---|---|
| aeromonas | APPROVED_DRUGS | 16 味全留 | tilapia-fao-casip-2009 病害表 MAS 行“综合病症” | tilapia-fao-casip-2009 + 病原库该条 basis |
| edwardsiella | APPROVED_DRUGS | 10 味；两种疫苗不适用 | tilapia-fao-casip-2009 爱德华菌病行；koi-moa-gg573 三类 | 同左 + 各药标准 |
| streptococcus | NO_APPROVED_DRUG | 同病原库 | tilapia-fao-casip-2009 链球菌病行（症状）；tilapia-fao-v9551e-bact §3.1.1 Diagnosis（“signs develop within 3–4 days”“Exophthalmus is characteristic of the chronic stage”“erratic swimming, swimming in circles”）、Pathology（“mortality becomes massive (50–60% of the stock)”）、Epizootiology（“Handling promotes a transition from the chronic state to outbreaks of acute disease”；S. shiloi“the aetiological origin for streptococosis in overwintering (cold stressed) tilapia”）；koi-moa-gg573 三类 | tilapia-fao-casip-2009、tilapia-fao-v9551e-bact、koi-moa-gg573、moa-mbz-2026、ivdc-vdb、ivdc-sms |
| ich | NO_APPROVED_DRUG | 同病原库 | tilapia-fao-casip-2009 纤毛虫病行；koi-moa-gg573 三类 | — |
| trichodina | APPROVED_DRUGS | 苦参末、雷丸槟榔散 | tilapia-fao-v9551e-protozoa“New born cichlids, as soon as they were weaned from parental care, and sometimes before, became heavily infected by trichodinids” | — |
| chilodonella | NO_APPROVED_DRUG | 硫酸铜硫酸亚铁粉未列罗非鱼 | tilapia-fao-v9551e-protozoa（丽鱼科幼鱼常见；以色列越冬杂交罗非鱼、南非 O. mossambicus；“Late winter and early spring mass mortalities (even when temperatures were already rising above 15°C)… were associated with C. piscicola hyperinfections”；“Fish succumbing in early winter were predominantly hyperinfected by C. hexasticha”） | — |
| dactylogyrus / gyrodactylus | APPROVED_DRUGS | 阿苯达唑粉、苦参末、三种菊酯；辛硫磷、敌百虫暂不列并在 summary 说明 | tilapia-fao-casip-2009 单殖吸虫行；koi-moa-gg573 三类 | — |

**设计稿原想写的“高温季链球菌病”没有写进去**：本轮找到的合格出处（FAO 两份、第573号）都没有罗非鱼链球菌病高温季节或发病水温的原文；FAO CIFA 技术文件 31 反而写的是与越冬受冻和操作应激有关。国内综述里有“26–34℃”等数字，但属于期刊综述，不在出处范围内，不用。行标 SC/T 7235-2020《罗非鱼链球菌病诊断规程》检索到标准号，但未取到原文，不引用。

## 4 新写条目：字段 → 出处

### 4.1 tilv 罗非鱼湖病毒病（tilapia-woah-tilv-card）

| 字段 | 出处位置 |
|---|---|
| latin | §1.3“classified by the ICTV as Tilapia tilapinevirus” |
| hosts | §3.1（S. galilaeus、O. niloticus、O. niloticus × O. aureus 死亡记录；实验感染 Osphronemus goramy 死亡）；§3.2（“fingerlings were mainly affected”；“approximately 90% mortality in red tilapia fingerlings within one months of stocking into cages”） |
| signs | §5.2（“opacity of the lens and in advanced cases ruptured lens… skin erosions, haemorrhages in the leptomeninges and congestion of the spleen”）；§8.1 疑似病例定义；§6“up to 90%” |
| confirmation | §8.2（罗非鱼脑原代细胞、E-11 细胞培养）；§8.3（四种 PCR，两种实时荧光 RT-qPCR 推荐） |
| tilapia_note | §2.3（与转塘、应激有关，“No other factors (temperature, salinity, etc.) have been identified”）；§2.1（可能垂直传播）；§5.4（WOAH 新发病，2022 年大会同意列入法典名录）；第573号未列 |
| prevention / summary | §9（限制从已知疫区调运活罗非鱼、通用生物安全、常用消毒剂按条件使用有效；“no published methods have been shown to be effective in limiting the impact of an outbreak”）；明白纸2号生物制品（序号127–134）没有本病疫苗 |

### 4.2 isknv 传染性脾肾坏死病（tilapia-woah-mpagrus1-card）

| 字段 | 出处位置 |
|---|---|
| name | koi-moa-gg573 二类“传染性脾肾坏死病” |
| latin | §1.4（M. pagrus1 含 RSIV、ISKNV、TRBIV 三个基因组） |
| hosts | §3.1（50 多种、30 科；ISKNV 感染丽鱼科等观赏鱼及鳜、美国红鱼、尖吻鲈、尼罗罗非鱼）；§3.2“All life stages are affected” |
| signs | §5.2（可无症状；贫血鳃白、游动异常、鳃出血点、脾肾肿大、鳍和皮肤出血、眼突、腹水） |
| confirmation | §8.2（组织学不能区分基因组；推荐 PCR“will not differentiate genogroup”）；§8.3（需常规 PCR 加测序） |
| reportable | koi-moa-gg573 二类；koi-aepl-2021 第三十一条；文字照锦鲤库二类条目写法 |
| tilapia_note | §3.1（尼罗罗非鱼为易感种）；§10（水质差、调运病鱼或疫情后外观健康鱼、工具转移、水温波动尤其升温）；§2.3（He et al. 2002：鳜 20℃ 以上才发病）。M1 删去“加纳沃尔特湖”一句：卡片正文没有，只见于参考文献标题 |
| treatment | 明白纸2号序号133“鳜传染性脾肾坏死病灭活疫苗（NH0618株）／D253／仅用于接种健康鳜／无需制定”——罗非鱼不适用；卡片 §9 提到的日本商品疫苗不是国内批准，不写 |

### 4.3 columnaris 柱状黄杆菌病（烂鳃病）

| 字段 | 出处位置 |
|---|---|
| hosts | tilapia-fao-casip-2009 病害表；koi-fao-ac264e 第6章 Bacterial gill rot（草鱼、青鱼、鳙、鲤） |
| signs | tilapia-fao-casip-2009 柱状菌病行“鳍损坏和/或皮肤和或/鳍上有不规则的发白到灰色斑点；鳃发白，有坏疽”（英文 “pale, necrotic lesions on gills”，“坏疽”改写为“坏死灶”） |
| confirmation | 通用做法（同锦鲤库，非逐字出处） |
| tilapia_note | 不写（M1 删去）：原句出自 koi-fao-ac264e Bacterial gill rot（以草鱼等为主的 15℃ / 20℃ 数据），不是罗非鱼的资料，不放在“罗非鱼特点”下 |
| actions | 通用处置；锦鲤库原有“亚硝酸盐增强黏附”一句出自期刊论文，本表删去 |

### 4.4 saprolegnia 水霉病

| 字段 | 出处位置 |
|---|---|
| hosts | koi-fao-ac264e Saprolegniasis（“any developmental stage of all the cultured species”）；tilapia-fao-casip-2009 病害表 |
| signs | tilapia-fao-casip-2009 水霉病行（游动无力；白、灰或褐色棉絮状菌落；肌肉开放性损伤） |
| actions 第2条 / prevention 第1条 | koi-fao-ac264e（“invades wounds inflicted during netting”） |
| tilapia_note | 不写：本轮出处里没有罗非鱼水霉病的特有说法（接口和页面对没有 tilapia_note 的条目不显示该栏） |

## 5 新写条目的药（全部字段照原文，含休药期）

收药口径：明白纸2号 / 兽药质量标准主治写了该病名；适用对象按第2节的从宽口径。药物对象从锦鲤库同名条目逐字复制（锦鲤那次已逐格核过原文，本轮又抽对了主治和用法用量），只**新增 `withdrawal`**：

- 除恩诺沙星外的 15 份说明书范本 / 标准原文没有【休药期】项（本轮逐份查过），所以写“说明书范本未列 / 说明书未列 / 标准未列”，再接明白纸2号休药期列原文“无需制定”。
- 恩诺沙星粉（水产用）：标准原文（vstd-enrofloxacin）【休药期】“500 度日”，明白纸2号序号5 休药期也是“500 度日”，与病原库该药 `withdrawal` 一致。

| 条目 | 药名 | 适用对象（明白纸2号） | 主治 / 适应证中的病名 | withdrawal | 出处 |
|---|---|---|---|---|---|
| columnaris | 恩诺沙星粉（水产用） | 水产养殖动物 | 烂鳃病 | 500度日 | vstd-enrofloxacin；明白纸序号5 |
| columnaris | 大黄末 | 鱼 | 烂腮 | 说明书未列；明白纸2号：无需制定 | koi-vsms-dahuangmo-cvp（图片核对）；序号69 |
| columnaris | 大黄末（水产用） | 鱼 | 细菌性烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-dahuangmo-sc；序号75 |
| columnaris | 大黄芩鱼散 | 鱼、虾 | 烂鳃 | 说明书未列；明白纸2号：无需制定 | koi-vsms-dhqy-cvp（图片核对）；序号70 |
| columnaris | 穿梅三黄散 | 鱼 | 烂鳃 | 说明书未列；明白纸2号：无需制定 | koi-vsms-cmsh-cvp（图片核对）；序号72 |
| columnaris | 大黄芩蓝散 | 鱼 | 烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-dhql；序号77 |
| columnaris | 大黄五倍子散 | 鱼、鳖 | 烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-dhwbz；序号79 |
| columnaris | 三黄散（水产用） | 鱼 | 烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-sanhuang-sc；序号80 |
| columnaris | 山青五黄散 | 鱼 | 细菌性烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-sqwh；序号81 |
| columnaris | 双黄苦参散 | 鱼 | 烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-shkushen；序号86 |
| columnaris | 加减消黄散（水产用） | 鱼 | 烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-jjxh；序号90 |
| columnaris | 地锦鹤草散 | 鱼 | 烂鳃 | 标准未列；明白纸2号：无需制定 | koi-vstd-djhc；序号93 |
| columnaris | 板蓝根末 | 鱼 | 烂鳃 | 标准未列；明白纸2号：无需制定 | koi-vstd-blgm；序号101 |
| columnaris | 青板黄柏散 | 鱼 | 烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-qbhb；序号105 |
| columnaris | 蒲甘散 | 鱼 | 烂鳃 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-pugan；序号118 |
| saprolegnia | 五倍子末 | 水产动物 | 水产动物水霉病 | 说明书范本未列；明白纸2号：无需制定 | koi-vsms-wubeizi；序号87 |

**不列 / 未能核实：**
- columnaris：氟甲喹粉、溴氯海因、高碘酸钠（原文把烂鳃限定为气单胞菌、弧菌等其他细菌引起）、氟苯尼考粉等其他药——沿用锦鲤表第4节的判断。
- saprolegnia：复方甲霜灵粉（明白纸2号序号14，适用“淡水鱼”）——原文未能核实（锦鲤那次国家兽药基础数据库检索不到、公告原文也没找到），**未能核实，不列**。
- tilv：无药（明白纸2号无本病疫苗、无抗病毒药）。
- isknv：鳜传染性脾肾坏死病灭活疫苗原文“仅用于接种健康鳜”，罗非鱼不适用；无其他药。

## 6 出处 id

- **新增（`tilapia-` 前缀，5 个）**：tilapia-fao-casip-2009、tilapia-fao-v9551e-bact、tilapia-fao-v9551e-protozoa、tilapia-woah-tilv-card、tilapia-woah-mpagrus1-card（标题、定位、网址见 `tilapia.json` 的 `sources`）。
- **复用锦鲤库（18 个）**：koi-moa-gg573、koi-aepl-2021、koi-fao-ac264e 和 15 个 koi-vsms-* / koi-vstd-*。为了让罗非鱼资料自成一体，`tilapia.json` 的 `sources` 里把这 18 个对象从 `koi_disease_knowledge.json` **原样复制**了一份（id、内容都不改）；接口若同时合并锦鲤和罗非鱼出处，同 id 内容完全一样，不会冲突。
- **复用病原库（不在 `sources` 里重复登记）**：moa-mbz-2026、ivdc-vdb、ivdc-sms、moa-gg804 和各 vstd-* / vsms-*；组装接口时须能从病原库 `sources` 解析这些 id。

## 7 图片候选（只记录，未下载任何图片）

见 `tilapia.json` 的 `image_candidates`。授权均取自 Europe PMC 元数据的 `license: cc by`，版本号（多为 4.0）下载前要在原文页核对。引用条目沿用病原库已有图片，不另找。

| 条目 | 候选 | 备注 |
|---|---|---|
| tilv | Mugimba 2020 Sci Rep 图3（组织切片）；Abdullah 2022 Vet World 图1（外观） | 后者混有红鳍银鲫且合并细菌感染，需裁图改说明 |
| isknv | França e Silva 2024 Animals 图1（外观）、图3（切片） | 尼罗罗非鱼人工感染 |
| columnaris | Xu 2024 Biology 图1 | 病原写作 Flavobacterium davisii，**是否算柱状黄杆菌请用户定**；不行就沿用锦鲤库 koi-columnaris-1/2/3（非罗非鱼） |
| saprolegnia | El Gamal 2023 Sci Rep 图1（外观）、图6C（切片） | 尼罗罗非鱼人工感染 |

## 8 待用户确认（Concerns）

1. **辛硫磷、敌百虫（溶液 / 精制粉）三味暂不列**（指环虫、三代虫）。辛硫磷原文“鲌、鲴和鲷慎用”，罗非鱼市场俗称“台湾鲷”“潮鲷”；敌百虫原文“特种水产动物慎用”，原文没界定特种水产动物是否含罗非鱼。按“罗非鱼落在慎用范围内的不留”从严处理。如用户认定罗非鱼不属“鲷”、不属“特种水产动物”，这三味可按病原库原样加回（适用对象原文都能涵盖罗非鱼）。
2. **斜管虫在罗非鱼页是“未查到批准药物”**，而鱼类通用页列了硫酸铜硫酸亚铁粉——这是适用鱼种口径造成的（原文只点名九种鱼、无“等”），两边不矛盾，但用户可能会注意到差异。
3. **“高温季链球菌病”没有写**（见第3节末），合格出处里找不到；tilapia_note 写的是 FAO 原文的操作应激、越冬受冻。
4. **罗非鱼湖病毒病不加上报提示**：不在第573号名录（WOAH 已列入法典名录），按“reportable 只给二类”处理；处置第1条写的是“联系水产技术推广或疫病预防控制机构送检”。
5. columnaris 的病名用了“柱状黄杆菌病（烂鳃病）”，药物原文写的是“烂鳃”泛指，未点名柱状黄杆菌，summary 已说明（同锦鲤库口径）。
6. 新写条目“怎么确认”中 columnaris、saprolegnia 两条是通用说法，没有逐字出处（同锦鲤库）。
