# 锦鲤病害内容对照表（逐格带出处）

> 2026-11-28 整理。Task 1 交付物，供 Task 3 写入 `src/huahai_iot_admin/data/koi_disease_knowledge.json`。
> 规则：药物只列一手原文写明该病名或病原、且适用对象对得上鲤（见 Global Constraints 口径）的；适用对象、适应证、用法用量、疗程、不能用于、注意事项逐字照抄原文（只把原文半角标点改成全角、全角数字改成半角，与 `PATHOGEN_DRUG_TABLE_20261128.md` 做法一致）。全表**不写休药期**。病毒病只列国家批准疫苗和原文主治对得上的国标中药。原文没有的格子写“标准未列”或“见产品说明书”。
> 本表只是参考资料整理，不构成诊疗处方；实际用药以所购产品说明书和执业兽医意见为准。

## 1 条目清单

分类只用 `virus` / `bacteria` / `parasite` / `fungus`。顺序即资料文件里的条目顺序（风险提示同档排序用）。

| 序 | id | 名称 | 分类 | 方式 | 结论 | 会感染鲤 / 锦鲤的出处（原文摘句 + 位置） |
|---|---|---|---|---|---|---|
| 1 | khv | 锦鲤疱疹病毒病 | virus | 新写 | 上 | koi-woah-khv §2.2.1：“all varieties and subspecies of common carp”；§2.2.3：“such as koi or ghost (koi × common) carp” |
| 2 | svc | 鲤春病毒血症 | virus | 新写 | 上 | koi-woah-svc §2.2.1 易感种表：“Cyprinus carpio common carp (all varieties and subspecies)” |
| 3 | cev | 鲤浮肿病 | virus | 新写 | 上 | koi-zawisza-2024 引言：koi sleepy disease（锦鲤昏睡病）为 CEV 引起；正文以锦鲤和鲤做感染试验。另：koi-moa-gg573 二类“鱼类病”列“鲤浮肿病” |
| 4 | aeromonas | 嗜水气单胞菌 | bacteria | 引用 | 上 | 引用病原知识库；嗜水气单胞菌败血症灭活疫苗原文“淡水鱼类特别是鲤科鱼”（vstd-vac-ah，moa-mbz-2026 2号序号130） |
| 5 | veronii | 维氏气单胞菌 | bacteria | 引用 | 上 | 引用病原知识库（宿主“淡水鱼”） |
| 6 | columnaris | 细菌性烂鳃病 | bacteria | 新写 | 上 | koi-fao-ac264e 第6章 Bacterial gill rot：“affects grass carp, black carp, bighead, common carp and other fishes”；koi-declercq-2013 Figure 6 图注：“Gill section of a koi carp infested with F. columnare” |
| 7 | lepidorthosis | 竖鳞病 | bacteria | 新写 | 上 | koi-fao-ac264e 第6章 Vertical scale disease：“mainly infects common carp, crucian carp” |
| 8 | ich | 小瓜虫 | parasite | 引用 | 上 | 引用病原知识库；koi-moa-gg573 三类“鱼类病”列“小瓜虫病” |
| 9 | trichodina | 车轮虫 | parasite | 引用 | 上 | vstd-cuso4-feso4 适应证原文点名“鲤”的车轮虫 |
| 10 | chilodonella | 斜管虫 | parasite | 引用 | 上 | vstd-cuso4-feso4 适应证原文点名“鲤”的斜管虫 |
| 11 | dactylogyrus | 指环虫 | parasite | 引用 | 上 | vstd-phoxim 适应证：寄生于“鲤、鲫和鳊等鱼体上的…指环虫” |
| 12 | gyrodactylus | 三代虫 | parasite | 引用 | 上 | vstd-phoxim 适应证：寄生于“鲤、鲫和鳊等鱼体上的…三代虫” |
| 13 | lernaea | 锚头鳋 | parasite | 引用 | 上 | vstd-phoxim 适应证：寄生于“鲤、鲫和鳊等鱼体上的…锚头鳋” |
| 14 | argulus | 鱼鲺病 | parasite | 新写 | 上 | vstd-phoxim 适应证：寄生于“鲤、鲫和鳊等鱼体上的…鲺”；koi-fao-v9551e §18.4：A. japonicus“introduced to southern Africa on carp and/or goldfish” |
| 15 | myxozoa | 黏孢子虫 | parasite | 引用 | 上 | vstd-diclazuril 原文“鲤科鱼类黏孢子虫” |
| 16 | saprolegnia | 水霉病 | fungus | 新写 | 上 | koi-fao-ac264e 第6章 Saprolegniasis：“any developmental stage of all the cultured species”（该章所述养殖种类含鲤）；koi-vsms-wubeizi【主治】“水产动物水霉病” |
| — | ichthyobodo | 鱼波豆虫病 | parasite | 新写候选 | **不上** | 见下方说明 |

**不上的条目：**

- `ichthyobodo` 鱼波豆虫病：本轮没有取到能逐字核对“感染鲤 / 锦鲤”的权威原文。候选出处 Todal 等 2004（Diseases of Aquatic Organisms 58:9–16）摘要只见“两种鲤科鱼”，作者与宿主原文未能打开核对（int-res 返回 429，PMC 有浏览器校验墙）；找到的其他材料是商品手册或州政府科普页，不合格。另外：明白纸2号所列药物中没有适应证点名鱼波豆虫（口丝虫）的（硫酸铜硫酸亚铁粉原文为“鳃隐鞭虫”，不是同一种虫）。按“查不到就不上”处理。

**分类说明：** 水霉（Saprolegnia）在生物学上属卵菌，不是真菌；资料文件分类只有四种，按国内习惯归“真菌”（`fungus`），详情页可在 `koi_note` 里不另说明。竖鳞病是按症状命名的病，原文病原说法不一（见第2节），按细菌病归类。

## 2 新条目内容

### 2.1 新写条目（7 条）

#### khv 锦鲤疱疹病毒病

| 字段 | 内容 | 出处 |
|---|---|---|
| 中文名 | 锦鲤疱疹病毒病 | koi-moa-gg573（病名写法） |
| 拉丁名 | Cyprinid herpesvirus 3（CyHV-3，锦鲤疱疹病毒 KHV） | koi-woah-khv §1 |
| 宿主 | 鲤的各个品种和亚种（含锦鲤）及鲤的杂交种；锦鲤、鲤最易感；仔鱼不易感，1 龄以内的幼鱼更易感 | koi-woah-khv §2.2.1、§2.2.3、§2.3.2 |
| 症状 | 死亡数明显增加；皮肤局部或大片表皮脱落，出现不规则的苍白或发红斑块，体表或鳃黏液过多或过少，皮肤摸起来像砂纸；眼球凹陷；皮肤和鳍基部出血、烂鳍；鳃从苍白坏死斑到大面积变色、严重坏死；鱼无精打采、离群，聚在进水口或池边，浮头 | koi-woah-khv §2.3.2、§2.3.3 |
| 怎么确认 | 症状没有特异性，肉眼不能确诊（“There are no pathognomic gross lesions”，§2.3.3）；须由具备资质的实验室按 WOAH 手册或国家标准方法检测（如 PCR）。病鱼常同时有细菌或寄生虫感染，会影响死亡率和症状（§2.3.1：“Secondary and concomitant bacterial or parasitic infections are commonly seen”）；鳃部单殖吸虫等外寄生虫合并感染会改变肉眼病变（§2.3.3） | koi-woah-khv §2.3.1、§2.3.3、第4节 |
| 上报提示（reportable.text） | 锦鲤疱疹病毒病属于二类动物疫病（农业农村部公告第573号）。依《动物防疫法》第三十一条，发现动物染疫或者疑似染疫的，应当立即向所在地农业农村主管部门或者动物疫病预防控制机构报告，并迅速采取隔离等控制措施。疑似时请先报告，不要自行用药，不要转移鱼和水。 | basis：koi-moa-gg573、koi-aepl-2021（第三十一条） |

处置步骤（actions）：

1. 疑似时先按上方提示向当地农业农村主管部门或动物疫病预防控制机构报告。
2. 立即隔离病鱼，停止并池、调鱼和出售，病池的鱼和水都不要转移。
3. 不要自行用药：目前没有化学治疗办法，抗菌药对病毒无效（koi-woah-khv §2.4.2）。
4. 网具、桶、水管等工具专池专用，人员进出病池前后清洗消毒；死鱼及时捞出，按主管部门要求处理。
5. 检查溶解氧、氨氮、水温，减少投喂和惊扰，避免捕捞、运输等应激。
6. 按主管部门或执业兽医的要求采样送检，等结果出来再决定下一步。

用药（treatment）：

| 字段 | 内容 | 出处 |
|---|---|---|
| status | VACCINE_PREVENTION | — |
| summary | 目前国内没有国家批准的疫苗和治疗药物；以预防和生物安全管理为主，不要滥用抗菌药。 | moa-mbz-2026 2号生物制品（序号127–134）无此病疫苗、化学药品无抗病毒药；koi-woah-khv §2.4.1“not currently widely available” |
| drugs | 无（见第4节 khv） | — |
| prevention | ① 新引进的鱼来自无病来源，先在单独的检疫池隔离观察，WOAH 建议检疫至少 4 周到 2 个月再与原有鱼混养。② 定期给鱼池消毒，工具化学消毒，操作轻柔避免应激，死鱼安全处理。③ 水产养殖规范用药“五个不用”：一不用禁停用药物；二不用假劣兽药；三不用原料药；四不用人用药；五不用未批准为水产养殖用兽药的药物。 | ①② koi-woah-khv §2.4.7（“quarantined for a minimum of 4 weeks to 2 months”）；③ moa-mbz-2026 1号 第1页（P1） |
| basis | koi-woah-khv、moa-mbz-2026、koi-moa-gg573 | — |

#### svc 鲤春病毒血症

| 字段 | 内容 | 出处 |
|---|---|---|
| 中文名 | 鲤春病毒血症 | koi-moa-gg573 |
| 拉丁名 | Carp sprivivirus（鲤春病毒血症病毒，SVCV） | koi-woah-svc §1 |
| 宿主 | 鲤（各品种和亚种，含锦鲤）、草鱼、鳙、金鱼、欧鳊（Abramis brama）、斑马鱼等鲤科鱼，以及原文表中所列鲶科（Siluridae）鱼类 | koi-woah-svc §2.2.1 易感种表 |
| 症状 | 鱼无精打采、离群，聚在进水口或池边，部分失去平衡；最明显的是腹部膨大和出血（皮肤、鳍基、眼、鳃）；体色变黑、眼球突出；肛门红肿，拖黏液样粪便；突然死亡时可能看不到症状 | koi-woah-svc §2.3.2 |
| 怎么确认 | 症状没有特异性（“no pathognomonic gross lesions”，§2.3.3）；须由具备资质的实验室按 WOAH 手册或国家标准方法做病毒分离、核酸检测等 | koi-woah-svc §2.3.3、第4节 |
| 上报提示（reportable.text） | 鲤春病毒血症属于二类动物疫病（农业农村部公告第573号）。依《动物防疫法》第三十一条，发现动物染疫或者疑似染疫的，应当立即向所在地农业农村主管部门或者动物疫病预防控制机构报告，并迅速采取隔离等控制措施。疑似时请先报告，不要自行用药，不要转移鱼和水。 | basis：koi-moa-gg573、koi-aepl-2021 |

处置步骤（actions）：

1. 疑似时先按上方提示向当地农业农村主管部门或动物疫病预防控制机构报告。
2. 立即隔离病鱼，停止并池、调鱼和出售，病池的鱼和水都不要转移。
3. 不要自行用药：没有经过验证的治疗药物（koi-woah-svc §2.4.2）。
4. 工具专池专用、清洗消毒，死鱼及时捞出，按主管部门要求处理。
5. 降低密度，减少运输、捕捞等应激；检查水质。
6. 按主管部门或执业兽医的要求采样送检。

用药（treatment）：

| 字段 | 内容 | 出处 |
|---|---|---|
| status | VACCINE_PREVENTION | — |
| summary | 目前没有国家批准的疫苗和治疗药物；以预防和生物安全管理为主，不要滥用抗菌药。 | moa-mbz-2026 2号生物制品无此病疫苗；koi-woah-svc §2.4.1“A safe and effective vaccine is not currently available” |
| drugs | 无 | — |
| prevention | ① 防控主要靠避免接触病毒并做好卫生。② 冬季和早春降低放养密度可减少病毒传播。③ 运输应激后，检疫中的鱼也可能发病，新鱼要隔离观察。④ 水产养殖规范用药“五个不用”（同 khv ③）。 | ①② koi-woah-svc §2.4.7；③ koi-woah-svc §2.3.5；④ moa-mbz-2026 1号（P1） |
| basis | koi-woah-svc、moa-mbz-2026、koi-moa-gg573 | — |

#### cev 鲤浮肿病

| 字段 | 内容 | 出处 |
|---|---|---|
| 中文名 | 鲤浮肿病（锦鲤昏睡病） | koi-moa-gg573（“鲤浮肿病”）；koi-zawisza-2024（koi sleepy disease） |
| 拉丁名 | Carp edema virus（CEV，鲤浮肿病毒） | koi-zawisza-2024 |
| 宿主 | 鲤和锦鲤；锦鲤感染后 6–9 天出现症状，死亡率可达 100% | koi-zawisza-2024 引言、结果 |
| 症状 | 鱼侧躺、对刺激反应差；眼球凹陷；鳃肿胀、坏死；皮肤出血和病灶，局部黏液分泌过多形成白斑 | koi-zawisza-2024 §1 Introduction（“lying on one side of the body and by poor response to stimuli”；“enopthalmia (sunken eyes), swelling and necrotic gills”）；§3 Results：18℃组锦鲤病毒载量最高、鳃部病变最重 |
| 怎么确认 | 症状不能确诊；须由具备资质的实验室做核酸检测 | koi-zawisza-2024（检测方法为 PCR）；通用做法 |
| 上报提示（reportable.text） | 鲤浮肿病属于二类动物疫病（农业农村部公告第573号）。依《动物防疫法》第三十一条，发现动物染疫或者疑似染疫的，应当立即向所在地农业农村主管部门或者动物疫病预防控制机构报告，并迅速采取隔离等控制措施。疑似时请先报告，不要自行用药，不要转移鱼和水。 | basis：koi-moa-gg573、koi-aepl-2021 |

处置步骤（actions）：

1. 疑似时先按上方提示报告。
2. 立即隔离病鱼，停止并池、调鱼和出售，病池的鱼和水都不要转移。
3. 不要自行用药。
4. 工具专池专用、清洗消毒，死鱼及时捞出。
5. 检查溶解氧和水温，减少惊扰和运输。
6. 按主管部门或执业兽医的要求采样送检。

用药（treatment）：

| 字段 | 内容 | 出处 |
|---|---|---|
| status | VACCINE_PREVENTION | — |
| summary | 目前没有国家批准的疫苗和治疗药物；以预防和生物安全管理为主，不要滥用抗菌药。 | moa-mbz-2026 2号生物制品无此病疫苗；化学药品无抗病毒药 |
| drugs | 无 | — |
| prevention | ① 水产养殖规范用药“五个不用”（同 khv ③）。② 购买正规兽药：包装须有农业农村部核发的兽药产品批准文号（或进口兽药注册证号）和兽药追溯二维码；可在中国兽药信息网“国家兽药基础数据库”查询。 | ① moa-mbz-2026 1号（P1）；② moa-mbz-2026 3号（P5） |
| basis | koi-zawisza-2024、moa-mbz-2026、koi-moa-gg573 | — |

注：本表没有找到 WOAH 或国家 / 行业标准里关于鲤浮肿病预防措施的可引用原文（SC/T 7229《鲤浮肿病诊断规程》本轮未取到全文），所以 prevention 只写通用用药规范。

#### columnaris 细菌性烂鳃病

| 字段 | 内容 | 出处 |
|---|---|---|
| 中文名 | 细菌性烂鳃病（常见病原为柱状黄杆菌） | 本表命名（2026-11-28 用户裁定） |
| 拉丁名 | Flavobacterium columnare（柱状黄杆菌，常见病原；koi-fao-ac264e 用旧名 Myxococcus piscicolus） | koi-declercq-2013；koi-fao-ac264e 第6章 Bacterial gill rot |
| 宿主 | 草鱼、青鱼、鳙、鲤等，草鱼为主；文献有锦鲤鳃部感染柱状黄杆菌的组织切片 | koi-fao-ac264e 第6章 Bacterial gill rot；koi-declercq-2013 Figure 6 |
| 症状 | 幼鱼多为急性，主要损伤鳃；成鱼急性或亚急性时鳃出现黄色坏死区；体表从背鳍基部开始出现鞍形病灶（“鞍背病”） | koi-declercq-2013 |
| 怎么确认 | 症状和其他鳃病相似，不能只看外观；由执业兽医或专业人员取鳃和体表病灶镜检，并做细菌分离鉴定 | 通用做法（未逐字引用） |

处置步骤（actions）：

1. 隔离病鱼，停止并池和调鱼，工具专池专用。
2. 检查水质：亚硝酸盐和池底有机物；文献指出亚硝酸盐高、有机负荷大会增强柱状黄杆菌的黏附（koi-declercq-2013 §6.1）。
3. 减少投喂，清除残饵和死鱼，适当换水，降低密度。
4. 操作轻柔，避免擦伤鳃和体表（文献指出体表或鳃要先受损细菌才易侵入，koi-declercq-2013）。
5. 请执业兽医诊断后再用药；抗菌药为处方药，须凭处方使用。

用药（treatment）：

| 字段 | 内容 | 出处 |
|---|---|---|
| status | APPROVED_DRUGS | — |
| summary | 以下药物原文批准用于细菌性烂鳃（泛指），原文没有点名柱状黄杆菌：恩诺沙星粉（处方药），以及大黄末、三黄散等中药；须执业兽医诊断后用药。 | 第4节 columnaris 各行出处 |
| drugs | 见第4节 columnaris | — |
| prevention | ① 带*的为兽用处方药，需凭借执业兽医开具的处方购买和使用。② 购买正规兽药（同 cev ②）。③ 水产养殖规范用药“五个不用”。 | ① moa-mbz-2026 2号说明第7条（P3）；② P5；③ P1 |
| basis | koi-fao-ac264e、koi-declercq-2013、moa-mbz-2026 及第4节各药出处 | — |

#### lepidorthosis 竖鳞病

| 字段 | 内容 | 出处 |
|---|---|---|
| 中文名 | 竖鳞病（又称松鳞病、鳞立病） | 本表命名；koi-fao-ac264e 称“vertical scale disease / pinecone disease” |
| 拉丁名 | 无单一病原：原文称点状假单胞菌（Pseudomonas punctata）“seems to be responsible”，日本资料认为是气单胞菌（Aeromonas sp.） | koi-fao-ac264e 第6章 |
| 宿主 | 主要感染鲤、鲫、草鱼、鲢，偶见金鱼；鲤繁殖期和越冬期多见 | koi-fao-ac264e 第6章 |
| 症状 | 体表粗糙，鳞片（多在后半身）竖起像松球；鳞囊内有半透明或带血的液体，轻压鳞片液体流出、鳞片脱落；鳍基发红、体表轻度出血，眼球突出、腹部膨大；后期游动迟缓、呼吸困难，腹部朝上 | koi-fao-ac264e 第6章 |
| 怎么确认 | 竖鳞是症状，腹水、肾病等多种原因都可能引起；由执业兽医或专业人员检查，必要时做细菌分离鉴定 | 通用做法（未逐字引用） |

处置步骤（actions）：

1. 隔离病鱼，停止并池和调鱼。
2. 检查水质和水温，减少投喂。
3. 捕捞、转池、放养时避免鱼体受伤（koi-fao-ac264e 第6章预防第1条）。
4. 请执业兽医诊断后再用药；抗菌药为处方药。

用药（treatment）：

| 字段 | 内容 | 出处 |
|---|---|---|
| status | APPROVED_DRUGS | — |
| summary | 国家批准：复方磺胺二甲嘧啶粉、氟甲喹粉（处方抗菌药，原文针对气单胞菌引起的竖鳞）和青板黄柏散、蒲甘散（中药）；须执业兽医诊断后用药。 | 第4节 lepidorthosis 各行出处 |
| drugs | 见第4节 lepidorthosis | — |
| prevention | ① 捕捞、转移、放养时避免鱼体受伤。② 带*的为兽用处方药，需凭借执业兽医开具的处方购买和使用。③ 水产养殖规范用药“五个不用”。 | ① koi-fao-ac264e 第6章；② P3；③ P1 |
| basis | koi-fao-ac264e、moa-mbz-2026 及第4节各药出处 | — |

注：koi-fao-ac264e 原文的治疗措施里有氯霉素（chloromycetin）注射和土霉素 / 金霉素拌饵；氯霉素是公告250号禁用药，土霉素不在明白纸2号水产用药清单内，**均不采用**。

#### argulus 鱼鲺病

| 字段 | 内容 | 出处 |
|---|---|---|
| 中文名 | 鱼鲺病 | 本表命名；国家标准原文写作“鲺”“鱼鲺” |
| 拉丁名 | Argulus spp.（鲺） | koi-fao-v9551e §18.4 |
| 宿主 | 青鱼、草鱼、鲢、鳙、鲤、鲫和鳊等淡水养殖鱼类 | vstd-phoxim【作用与用途】；vstd-trichlorfon-sol【作用与用途】 |
| 症状 | 体表可见附着的扁圆形虫体；口器刺伤处出现急性出血、发炎的伤口，虫体爬动造成刺激和擦伤，重度感染可慢性发炎、溃烂 | koi-fao-v9551e §18.4 Pathology（“acute haemorrhagic, inflamed wounds”） |
| 怎么确认 | 肉眼即可看到体表虫体，必要时由专业人员镜检鉴定 | koi-fao-v9551e §18.4；通用做法 |

处置步骤（actions）：

1. 隔离病鱼，停止并池和调鱼，新鱼先检查体表再入池。
2. 检查同池其他鱼的体表和鳍，确认感染范围。
3. 检查水质，减少惊扰。
4. 请执业兽医确认后用药；杀虫药多为处方药。敌百虫、辛硫磷原文无鳞鱼禁用，德系（少鳞、无鳞）锦鲤请勿使用这两种药（见第4节警示）。

用药（treatment）：

| 字段 | 内容 | 出处 |
|---|---|---|
| status | APPROVED_DRUGS | — |
| summary | 国家批准可用：敌百虫、辛硫磷、氰戊菊酯、溴氰菊酯（处方药）；敌百虫、辛硫磷原文无鳞鱼禁用。 | 第4节 argulus 各行出处 |
| drugs | 见第4节 argulus | — |
| prevention | ① 带*的为兽用处方药，需凭借执业兽医开具的处方购买和使用。② 购买正规兽药（P5）。③ 水产养殖规范用药“五个不用”。 | P3、P5、P1 |
| basis | vstd-phoxim、vstd-trichlorfon-sol、vstd-trichlorfon-pow、vstd-fenvalerate、vstd-deltamethrin、moa-mbz-2026、koi-fao-v9551e | — |

注：koi-fao-v9551e §18.4 写有鲺可传播鲤春病毒血症（“SVC has been transmitted via A. foliaceus”），可作为 `koi_note`：“鲺可传播鲤春病毒血症病毒，发现鲺要及时处理。”

#### saprolegnia 水霉病

| 字段 | 内容 | 出处 |
|---|---|---|
| 中文名 | 水霉病 | koi-vsms-wubeizi【主治】 |
| 拉丁名 | Saprolegnia spp.（水霉科） | koi-fao-ac264e 第6章（“family Saprolegniaceae”） |
| 宿主 | 各种养殖鱼类的各个发育阶段 | koi-fao-ac264e 第6章 |
| 症状 | 早期看不出；肉眼能看到时菌丝已侵入皮肤并向肌肉深处蔓延，体表长出灰白色棉絮状物；病鱼黏液增多，焦躁、在硬物上摩擦，肌肉腐烂，不吃食、游动缓慢直至死亡 | koi-fao-ac264e 第6章 |
| 怎么确认 | 肉眼可见棉絮状菌丝，由专业人员取样镜检确认 | 通用做法 |

处置步骤（actions）：

1. 隔离病鱼，停止并池和调鱼。
2. 检查鱼体有无伤口；水霉多从捕捞、运输、放养时造成的伤口侵入（koi-fao-ac264e 第6章）。
3. 检查水温和水质，及时捞出死鱼和残饵。
4. 请执业兽医确认后用药。

用药（treatment）：

| 字段 | 内容 | 出处 |
|---|---|---|
| status | APPROVED_DRUGS | — |
| summary | 国家批准可用：五倍子末（中药，原文主治水霉病、鳃霉病）。 | 第4节 saprolegnia |
| drugs | 见第4节 saprolegnia | — |
| prevention | ① 捕捞、运输、放养时避免鱼体受伤。② 购买正规兽药（P5）。③ 水产养殖规范用药“五个不用”。 | ① koi-fao-ac264e 第6章（“invades wounds inflicted during netting”）；② P5；③ P1 |
| basis | koi-fao-ac264e、koi-vsms-wubeizi、moa-mbz-2026 | — |

### 2.2 引用的 9 条（只写处置、用药状态、说明、预防）

预防措施统一从病原知识库已核对的 P1 / P3 / P5 里取（原文不改）；**P2（含“遵守休药期”）和 P4（《渔业法》养殖记录，水产口径）不用**。

- P1：水产养殖规范用药“五个不用”：一不用禁停用药物；二不用假劣兽药；三不用原料药；四不用人用药；五不用未批准为水产养殖用兽药的药物。（moa-mbz-2026 1号 第1页）
- P3：带*的为兽用处方药，需凭借执业兽医开具的处方购买和使用。（moa-mbz-2026 2号 说明第7条）
- P5：购买正规兽药：包装须有农业农村部核发的兽药产品批准文号（或进口兽药注册证号）和兽药追溯二维码；可在中国兽药信息网“国家兽药基础数据库”查询。（moa-mbz-2026 3号 第4页）

| id | actions（锦鲤口径） | status | summary | prevention | basis |
|---|---|---|---|---|---|
| ich | ① 隔离病鱼，停止并池和调鱼。② 检查水温、溶解氧、氨氮，减少投喂。③ 工具专池专用、清洗消毒。④ 请执业兽医刮片镜检确认，不要自行用未批准的药。 | NO_APPROVED_DRUG | 目前未查到国家批准的针对性药物；以预防和管理为主。 | P1、P5 | moa-mbz-2026、ivdc-vdb、ivdc-sms |
| trichodina | ① 隔离病鱼，停止并池和调鱼。② 检查水质，减少投喂，清除残饵。③ 工具专池专用。④ 请执业兽医镜检确认后用药。 | APPROVED_DRUGS | 国家批准可用：硫酸铜硫酸亚铁粉、苦参末、雷丸槟榔散。 | P1、P5 | vstd-cuso4-feso4、vstd-kushen、vstd-leiwan-binglang、moa-mbz-2026 |
| chilodonella | 同 trichodina | APPROVED_DRUGS | 国家批准可用：硫酸铜硫酸亚铁粉（原文点名鲤）。 | P1、P5 | vstd-cuso4-feso4、moa-mbz-2026 |
| dactylogyrus | ① 隔离病鱼，停止并池和调鱼。② 检查溶解氧，注意鱼是否浮头，必要时增氧。③ 工具专池专用。④ 请执业兽医取鳃镜检确认后用药；德系（少鳞、无鳞）锦鲤不能用敌百虫、辛硫磷。 | APPROVED_DRUGS | 国家批准可用：阿苯达唑粉、苦参末及敌百虫、辛硫磷、菊酯类杀虫药（多为处方药）；敌百虫、辛硫磷原文无鳞鱼禁用。 | P1、P3、P5 | vstd-albendazole、vstd-kushen、vstd-phoxim、vstd-trichlorfon-sol、vstd-trichlorfon-pow、vstd-fenvalerate、vstd-deltamethrin、vstd-beta-cypermethrin、moa-mbz-2026 |
| gyrodactylus | ① 隔离病鱼，停止并池和调鱼。② 检查水质，减少投喂。③ 工具专池专用。④ 请执业兽医刮片镜检确认后用药；德系（少鳞、无鳞）锦鲤不能用敌百虫、辛硫磷。 | APPROVED_DRUGS | 同 dactylogyrus | P1、P3、P5 | 同 dactylogyrus |
| lernaea | ① 隔离病鱼，停止并池和调鱼。② 检查同池鱼体表，看感染范围。③ 工具专池专用。④ 请执业兽医确认后用药；德系（少鳞、无鳞）锦鲤不能用敌百虫、辛硫磷。 | APPROVED_DRUGS | 国家批准可用：敌百虫、辛硫磷、菊酯类杀虫药（处方药）和雷丸槟榔散；敌百虫、辛硫磷原文无鳞鱼禁用。 | P1、P3、P5 | vstd-leiwan-binglang、vstd-phoxim、vstd-trichlorfon-sol、vstd-trichlorfon-pow、vstd-fenvalerate、vstd-deltamethrin、vstd-beta-cypermethrin、moa-mbz-2026 |
| myxozoa | ① 隔离病鱼，停止并池和调鱼。② 检查水质。③ 工具专池专用，死鱼及时捞出。④ 请执业兽医镜检鉴定虫种后用药。 | APPROVED_DRUGS | 国家批准可用：地克珠利预混剂（鲤科鱼类）、百部贯众散、盐酸氯苯胍粉（鱼类孢子虫病）。 | P1、P5 | vstd-diclazuril、vstd-baibu-guanzhong、vstd-robenidine、moa-mbz-2026 |
| aeromonas | ① 疑似细菌性败血症时先按上报提示报告。② 隔离病鱼，停止并池、调鱼和出售，病池的鱼和水不要转移。③ 检查溶解氧、氨氮、亚硝酸盐，减少投喂，清除残饵。④ 工具专池专用，死鱼及时捞出。⑤ 请执业兽医采样做细菌鉴定和药敏后再用药，不要自行用抗菌药。 | APPROVED_DRUGS | 国家批准：嗜水气单胞菌败血症灭活疫苗；治疗用磺胺类、多西环素、新霉素、氟甲喹等处方抗菌药，锦心口服液、地锦草末等中药，以及水体消毒药；须执业兽医诊断后用药。 | P1、P3、P5 | 同病原知识库 aeromonas 的 basis |
| veronii | 同 aeromonas | APPROVED_DRUGS | 无点名维氏气单胞菌的药；原文适应证为“气单胞菌”（属名）的药可用，须执业兽医诊断后用药。 | P1、P3、P5 | 同病原知识库 veronii 的 basis |

### 2.3 引用条目的疫病类别（round 1 按用户裁定新增）

只有公告第573号**二类**动物疫病带顶部上报提示（`reportable`）；**三类**只在条目文字里写一句（`koi_note`），不放顶部提示。

| id | 名录类别 | 写法 | 内容 | 出处 |
|---|---|---|---|---|
| aeromonas | 二类（“淡水鱼细菌性败血症”） | `reportable.text` | 淡水鱼细菌性败血症属于二类动物疫病（农业农村部公告第573号），嗜水气单胞菌可引起淡水鱼败血症。依《动物防疫法》第三十一条，发现动物染疫或者疑似染疫的，应当立即向所在地农业农村主管部门或者动物疫病预防控制机构报告，并迅速采取隔离等控制措施。疑似时请先报告，不要自行用药，不要转移鱼和水。 | basis：koi-moa-gg573（二类“鱼类病”）、koi-aepl-2021（第三十一条）、vstd-vac-ah（【作用与用途】“嗜水气单胞菌败血症”） |
| ich | 三类（“小瓜虫病”） | `koi_note` | 小瓜虫病属三类动物疫病（农业农村部公告第573号）。 | koi-moa-gg573 |
| myxozoa | 三类（名录写作“粘孢子虫病”） | `koi_note` | 黏孢子虫病（名录写作“粘孢子虫病”）属三类动物疫病（农业农村部公告第573号）。 | koi-moa-gg573 |
| gyrodactylus | 三类（“三代虫病”） | `koi_note` | 三代虫病属三类动物疫病（农业农村部公告第573号）。 | koi-moa-gg573 |
| dactylogyrus | 三类（“指环虫病”） | `koi_note` | 指环虫病属三类动物疫病（农业农村部公告第573号）。 | koi-moa-gg573 |

其余条目对照名录：车轮虫、斜管虫、锚头鳋、维氏气单胞菌、鱼鲺、水霉、竖鳞、细菌性烂鳃都不在公告第573号鱼类病名录里（三类鱼类病其余为真鲷虹彩病毒病、传染性胰脏坏死病、牙鲆弹状病毒病、鱼爱德华氏菌病、链球菌病、细菌性肾病、杀鲑气单胞菌病，均非本库条目）。veronii（维氏气单胞菌）同样可能引起淡水鱼败血症，但用户裁定只给 aeromonas 加，未加，见第7节。

## 3 引用条目的药名清单

口径：适用对象（明白纸2号原文，与病原知识库 `applies_to` 一致）点名“鲤”，或点名鲤科鱼并带“等鱼类 / 等鱼”，或为“鱼 / 淡水鱼 / 淡水养殖鱼类 / 鲤科鱼类 / 水产养殖动物”这类统称 → 列；只点名别的鱼且没有“等” → 不列。药名与 `pathogen_knowledge.json` 逐字一致。“加警示”= 资料文件该药写 `koi_warning`：`原文：无鳞鱼禁用。德系（少鳞、无鳞）锦鲤请勿使用。`

| 条目 | 药名 | 适用对象原文 | 列 / 不列 | 理由 |
|---|---|---|---|---|
| ich | （无药） | — | — | 病原知识库此条没有药 |
| trichodina | 硫酸铜硫酸亚铁粉（水产用） | 草鱼、鲢、鳙、鲫、鲤、鲈、桂花鱼、鳗鲡、胡子鲇（鲟、鲂、长吻鮠等鱼慎用） | 列 | 点名“鲤” |
| trichodina | 苦参末 | 鱼 | 列 | 统称“鱼” |
| trichodina | 雷丸槟榔散 | 鱼 | 列 | 统称“鱼” |
| trichodina | 复方甲苯咪唑粉 | 鳗鲡（日本鳗鲡等特种养殖动物慎用） | 不列 | 只点名鳗鲡 |
| chilodonella | 硫酸铜硫酸亚铁粉（水产用） | 草鱼、鲢、鳙、鲫、鲤、鲈、桂花鱼、鳗鲡、胡子鲇（鲟、鲂、长吻鮠等鱼慎用） | 列 | 点名“鲤” |
| dactylogyrus | 甲苯咪唑溶液（水产用） | 青鱼、草鱼、鲢、鳙、鳜、欧洲鳗鲡、美洲鳗鲡（斑点叉尾鮰、大口鲇禁用，特殊养殖品种慎用） | 不列 | 点名鱼种无“鲤”且无“等” |
| dactylogyrus | 复方甲苯咪唑粉 | 鳗鲡（日本鳗鲡等特种养殖动物慎用） | 不列 | 只点名鳗鲡 |
| dactylogyrus | 阿苯达唑粉（水产用） | 鱼 | 列 | 统称“鱼” |
| dactylogyrus | 苦参末 | 鱼 | 列 | 统称“鱼” |
| dactylogyrus | 辛硫磷溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲤、鲫和鳊等鱼（虾、蟹、无鳞鱼、淡水白鲳和鳜禁用，鲌、鲴和鲷慎用） | 列，**加警示** | 点名“鲤”；原文“无鳞鱼禁用” |
| dactylogyrus | 敌百虫溶液（水产用） | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 列，**加警示** | 统称“淡水养殖鱼类”；原文“无鳞鱼…禁用” |
| dactylogyrus | 精制敌百虫粉（水产用） | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 列，**加警示** | 同上 |
| dactylogyrus | 氰戊菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 列 | 点名鲤科鱼并带“等鱼类” |
| dactylogyrus | 溴氰菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 列 | 同上 |
| dactylogyrus | 高效氯氰菊酯溶液（水产用） | 青鱼、草鱼、鲢、鳙、鲤、鲫、鳊等鱼（虾、蟹和鱼苗禁用） | 列 | 点名“鲤” |
| gyrodactylus | 甲苯咪唑溶液（水产用） | 同 dactylogyrus | 不列 | 同 dactylogyrus |
| gyrodactylus | 复方甲苯咪唑粉 | 同上 | 不列 | 只点名鳗鲡 |
| gyrodactylus | 阿苯达唑粉（水产用） | 鱼 | 列 | 统称“鱼” |
| gyrodactylus | 苦参末 | 鱼 | 列 | 统称“鱼” |
| gyrodactylus | 辛硫磷溶液（水产用） | 同 dactylogyrus | 列，**加警示** | 同 dactylogyrus |
| gyrodactylus | 敌百虫溶液（水产用） | 同 dactylogyrus | 列，**加警示** | 同 dactylogyrus |
| gyrodactylus | 精制敌百虫粉（水产用） | 同 dactylogyrus | 列，**加警示** | 同 dactylogyrus |
| gyrodactylus | 氰戊菊酯溶液（水产用） | 同 dactylogyrus | 列 | 同 dactylogyrus |
| gyrodactylus | 溴氰菊酯溶液（水产用） | 同 dactylogyrus | 列 | 同 dactylogyrus |
| gyrodactylus | 高效氯氰菊酯溶液（水产用） | 同 dactylogyrus | 列 | 同 dactylogyrus |
| lernaea | 雷丸槟榔散 | 鱼 | 列 | 统称“鱼” |
| lernaea | 辛硫磷溶液（水产用） | 同 dactylogyrus | 列，**加警示** | 同 dactylogyrus |
| lernaea | 敌百虫溶液（水产用） | 同 dactylogyrus | 列，**加警示** | 同 dactylogyrus |
| lernaea | 精制敌百虫粉（水产用） | 同 dactylogyrus | 列，**加警示** | 同 dactylogyrus |
| lernaea | 氰戊菊酯溶液（水产用） | 同 dactylogyrus | 列 | 同 dactylogyrus |
| lernaea | 溴氰菊酯溶液（水产用） | 同 dactylogyrus | 列 | 同 dactylogyrus |
| lernaea | 高效氯氰菊酯溶液（水产用） | 同 dactylogyrus | 列 | 同 dactylogyrus |
| myxozoa | 地克珠利预混剂（水产用） | 鲤科鱼类 | 列 | 统称“鲤科鱼类” |
| myxozoa | 百部贯众散 | 淡水鱼 | 列 | 统称“淡水鱼” |
| myxozoa | 盐酸氯苯胍粉（水产用） | 鱼（斑点叉尾鮰慎用） | 列 | 统称“鱼” |
| aeromonas | 嗜水气单胞菌败血症灭活疫苗 | 淡水鱼类特别是鲤科鱼 | 列 | 统称淡水鱼类，并点名鲤科鱼 |
| aeromonas | 盐酸多西环素粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 复方磺胺二甲嘧啶粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 硫酸新霉素粉（水产用） | 鱼、虾、河蟹 | 列 | 统称“鱼” |
| aeromonas | 磺胺间甲氧嘧啶钠粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 复方磺胺嘧啶粉（水产用） | 鱼 | 列 | 统称“鱼”（适应证原文点名“草鱼、鲢、鲈、石斑鱼等”，带“等”，不影响） |
| aeromonas | 复方磺胺甲噁唑粉（水产用） | 鱼 | 列 | 统称“鱼” |
| aeromonas | 氟甲喹粉 | 鱼 | 列 | 统称“鱼” |
| aeromonas | 锦心口服液 | 淡水鱼 | 列 | 统称“淡水鱼” |
| aeromonas | 地锦草末 | 鱼 | 列 | 统称“鱼” |
| aeromonas | 溴氯海因粉（水产用） | 鱼、虾、蟹、鳖、贝、蛙等水产养殖动物 | 列 | 统称“鱼”“水产养殖动物” |
| aeromonas | 聚维酮碘溶液（水产用） | 水产养殖动物（冷水鱼慎用） | 列 | 统称“水产养殖动物” |
| aeromonas | 高碘酸钠溶液（水产用） | 鱼、虾、蟹等水产养殖动物（软体动物、鲑等冷水性鱼类慎用） | 列 | 统称 |
| aeromonas | 浓戊二醛溶液（水产用） | 水产养殖动物 | 列 | 统称 |
| aeromonas | 稀戊二醛溶液（水产用） | 水产养殖动物 | 列 | 统称 |
| aeromonas | 含氯石灰（水产用） | 水产养殖动物（苗种慎用） | 列 | 统称 |
| veronii | 硫酸新霉素粉（水产用） | 鱼、虾、河蟹 | 列 | 统称“鱼” |
| veronii | 磺胺间甲氧嘧啶钠粉（水产用） | 鱼 | 列 | 统称“鱼” |
| veronii | 复方磺胺嘧啶粉（水产用） | 鱼 | 列 | 统称“鱼” |
| veronii | 复方磺胺甲噁唑粉（水产用） | 鱼 | 列 | 统称“鱼” |
| veronii | 氟甲喹粉 | 鱼 | 列 | 统称“鱼” |
| veronii | 地锦草末 | 鱼 | 列 | 统称“鱼” |

计数：列 52 行（其中加警示 9 行：辛硫磷、敌百虫溶液、精制敌百虫粉 × dactylogyrus / gyrodactylus / lernaea），不列 5 行。病原知识库里原文带“无鳞”的只有这三味药（已逐条检索 `applies_to` / `not_for` / `notes`）。

## 4 新条目的药

列说明：适用对象取明白纸2号原文；适应证、用法用量、疗程、不能用于、注意事项取国家兽药标准或说明书范本原文（逐字；不收录贮藏、休药期条款）。“不能用于”对应资料文件 `not_for`，“注意事项”对应 `notes`。**全表无休药期。**

### khv / svc / cev（病毒病）

| 条目 | 药名 | 结论 | 理由 |
|---|---|---|---|
| khv、svc、cev | （无） | 不列任何药 | 明白纸2号生物制品（序号127–134）无这三种病的疫苗；58 个中药里没有主治点名这三种病的（黄连解毒散（水产用）原文“鱼类细菌性、病毒性疾病的辅助性防治”未点名具体病毒，按病原知识库已有裁定不列）；化学药不列（病毒病规则） |

### argulus 鱼鲺病（5 味，均取自 74 味药表，原文已逐格核过）

| 药名 | 类型 | 处方药 | 适用对象原文 | 适应证原文 | 用法用量原文 | 疗程 | 不能用于 | 注意事项 | koi_warning | 出处 |
|---|---|---|---|---|---|---|---|---|---|---|
| 辛硫磷溶液（水产用） | CHEMICAL | 是 | 青鱼、草鱼、鲢、鳙、鲤、鲫和鳊等鱼（虾、蟹、无鳞鱼、淡水白鲳和鳜禁用，鲌、鲴和鲷慎用） | 有机磷类杀虫药。用于杀灭或驱除寄生于青鱼、草鱼、鲢、鳙、鲤、鲫和鳊等鱼体上的中华鳋、锚头鳋、鲺、鱼虱、三代虫、指环虫、线虫等寄生虫。 | 以辛硫磷计。将本品用水充分稀释后，全池均匀泼洒：每1m³水体，0.01～0.012g。 | 标准未写疗程 | 虾、蟹、无鳞鱼、淡水白鲳和鳜禁用 | （1）禁与强氧化剂、碱性药物合用（2）鲌、鲴和鲷慎用（3）在水体缺氧时不得使用（4）水质较瘦，透明度高于30cm时，按低限剂量使用，苗种按低限剂量减半（5）春秋季节或水温低时按低限剂量使用（6）水深超过1.8m时，应慎用，以免用药后池底药物浓度过高。 | 原文：无鳞鱼禁用。德系（少鳞、无鳞）锦鲤请勿使用。 | vstd-phoxim；moa-mbz-2026 2号序号20 |
| 敌百虫溶液（水产用） | CHEMICAL | 是 | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 驱虫药和杀虫药。用于杀灭或驱除主要淡水养殖鱼类中华鳋、锚头鳋、鲺、鱼虱、三代虫、指环虫、线虫等寄生虫。 | 以敌百虫计。用水充分稀释后，全池均匀泼洒：每1m³水体，0.1～0.2g。 | 标准未写疗程 | 虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用 | 特种水产动物慎用；禁与碱性药物合用；水中溶氧低时不得使用；中毒时，用阿托品与碘解磷定等解救；水质较瘦，透明度高于30cm时，按低限剂量使用，苗种按低限剂量减半；春秋季节或水温低时按低限剂量使用；水深超过1.8m时，应慎用，以免用药后池底药物浓度过高。 | 原文：无鳞鱼禁用。德系（少鳞、无鳞）锦鲤请勿使用。 | vstd-trichlorfon-sol；moa-mbz-2026 2号序号21 |
| 精制敌百虫粉（水产用） | CHEMICAL | 是 | 淡水养殖鱼类（虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用，特种水产动物慎用） | 驱虫药和杀虫药。用于杀灭或驱除主要淡水养殖鱼类中华鳋、锚头鳋、鱼鲺、三代虫、指环虫、线虫、吸虫等寄生虫。 | 以敌百虫计。用水溶解并充分稀释后均匀泼洒：每1m³水体，0.18～0.45g。鱼苗用量减半。 | 标准未写疗程 | 虾、蟹、鳜、淡水白鲳、无鳞鱼、海水鱼禁用 | 特种水产动物慎用；禁与碱性药物合用；水中溶氧低时不得使用；中毒时，用阿托品与碘解磷定等解救。 | 原文：无鳞鱼禁用。德系（少鳞、无鳞）锦鲤请勿使用。 | vstd-trichlorfon-pow；moa-mbz-2026 2号序号22 |
| 氰戊菊酯溶液（水产用） | CHEMICAL | 是 | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 杀虫药。用于杀灭或驱除养殖青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类水体及体表锚头鳋、中华鳋、鱼虱、鲺、三代虫、指环虫等寄生虫。 | 以氰戊菊酯计。使用时将本品用水充分稀释。全池均匀泼洒：一次量，在水温15～25℃时，每1m³水体，1.5mg；在水温25℃以上时，每1m³水体，3mg。 | 病情严重可隔日重复使用一次。 | 虾、蟹和鱼苗禁用 | 缺氧水体禁用；使用本品前24小时和用药后72小时内不得使用消毒剂；严禁同其他药物合用；本品应妥善存放，废弃包装应妥善处理。 | — | vstd-fenvalerate；moa-mbz-2026 2号序号28 |
| 溴氰菊酯溶液（水产用） | CHEMICAL | 是 | 青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类（虾、蟹和鱼苗禁用） | 杀虫药。用于杀灭或驱除养殖青鱼、草鱼、鲢、鳙、鲫、鳊、黄鳝、鳜和鲇等鱼类水体及体表锚头鳋、中华鳋、鱼虱、鲺、三代虫、指环虫等寄生虫。 | 以溴氰菊酯计。全池均匀泼洒：使用时将本品用水充分稀释后，一次量，每1m³水体0.15～0.22mg。 | 标准未写疗程 | 虾、蟹和鱼苗禁用 | 缺氧水体禁用；使用本品前24小时和用药后72小时内不得使用消毒剂；严禁同其他药物合用；本品应妥善存放，废弃包装应妥善处理。 | — | vstd-deltamethrin；moa-mbz-2026 2号序号29 |

不列：高效氯氰菊酯溶液（水产用）——适应证原文未列“鲺”。

### columnaris 细菌性烂鳃病（15 味）

判定口径（本表裁定，见第 7 节 Concerns）：适应证 / 主治原文写有“烂鳃”（含原文写法“烂腮”），且没有把烂鳃限定为另一种具体病原引起；适用对象对得上。

| 药名 | 类型 | 处方药 | 适用对象原文 | 适应证原文 | 用法用量原文 | 疗程 | 不能用于 | 注意事项 | 出处 |
|---|---|---|---|---|---|---|---|---|---|
| 恩诺沙星粉（水产用） | CHEMICAL | 是 | 水产养殖动物 | 氟喹诺酮类抗菌药。用于治疗水产养殖动物由细菌性感染引起的出血性败血症、烂鳃病、打印病、肠炎病、赤鳍病、爱德华氏菌病等疾病。 | 以恩诺沙星计。拌饵投喂：一次量，每1kg体重，10～20mg。 | 连用5～7日。 | 标准未列 | 不良反应：可致幼年动物脊椎病变和影响软骨生长；可致消化系统不良反应。避免与含阳离子（Al³⁺、Mg²⁺、Ca²⁺、Fe²⁺、Zn²⁺）的物质等同时内服；避免与四环素、利福平、甲砜霉素和氟苯尼考等有拮抗作用的药物配伍。 | vstd-enrofloxacin；moa-mbz-2026 2号序号5 |
| 大黄末 | TCM | 否 | 鱼 | 【功能】健胃消食，泻热通肠，凉血解毒，破积行瘀。【主治】……鱼肠炎，烂腮，腐皮。 | ……拌饵投喂：每1kg体重，鱼5～10g；泼洒鱼池：每1m³水体，鱼2.5～4g。 | 说明书未写疗程 | 说明书未列 | 【不良反应】按规定剂量使用，暂未见不良反应。（【注意事项】只有家畜条目，与鱼无关，省略） | koi-vsms-dahuangmo-cvp；moa-mbz-2026 2号序号69 |
| 大黄末（水产用） | TCM | 否 | 鱼 | 【功能】健胃消食，泻热通肠，凉血解毒，破积行瘀。【主治】细菌性烂鳃、赤皮、腐皮和烂尾病。 | 全池泼洒，每1m³水体，鱼2.5～4g。 | 连用3日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-dahuangmo-sc；moa-mbz-2026 2号序号75 |
| 大黄芩鱼散 | TCM | 否 | 鱼、虾 | 【功能】清热解毒。【主治】烂鳃。 | 拌饵投喂：每1kg体重，鱼、虾1g。 | 连用3日。 | 说明书未列 | 【不良反应】按规定剂量使用，暂未见不良反应。【注意事项】暂无规定。 | koi-vsms-dhqy-cvp；moa-mbz-2026 2号序号70 |
| 穿梅三黄散 | TCM | 否 | 鱼 | 【功能】清热解毒。【主治】细菌性败血症，肠炎，烂鳃与赤皮病。 | 拌饵投喂：每1kg体重，鱼0.6g。 | 连用3～5日，必要时15日后可重复用药。 | 说明书未列 | 【不良反应】按规定剂量使用，暂未见不良反应。【注意事项】暂无规定。 | koi-vsms-cmsh-cvp；moa-mbz-2026 2号序号72 |
| 大黄芩蓝散 | TCM | 否 | 鱼 | 【功能】清热解毒，凉血止血。【主治】细菌感染引起的出血、烂鳃、肠炎与赤皮。 | 拌饵投喂，每1kg体重，鱼0.5g。 | 连用5日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-dhql；moa-mbz-2026 2号序号77 |
| 大黄五倍子散 | TCM | 否 | 鱼、鳖 | 【功能】清热解毒、收湿敛疮。【主治】细菌性肠炎、烂鳃、烂肢、疖疮与腐皮病。 | 拌饵投喂，每1kg体重，鱼、鳖0.5～1.0g。 | 连用5～7日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-dhwbz；moa-mbz-2026 2号序号79 |
| 三黄散（水产用） | TCM | 否 | 鱼 | 【功能】清热解毒。【主治】细菌性败血症、烂鳃、肠炎和赤皮。 | 拌饵投喂：每1kg体重，鱼0.5g。 | 连用4～6日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-sanhuang-sc；moa-mbz-2026 2号序号80 |
| 山青五黄散 | TCM | 否 | 鱼 | 【功能】清热泻火，理气活血。【主治】细菌性烂鳃、肠炎、赤皮和败血症。 | 拌饵投喂，每1kg体重，鱼2.5g。 | 连用5日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-sqwh；moa-mbz-2026 2号序号81 |
| 双黄苦参散 | TCM | 否 | 鱼 | 【功能】清热解毒。【主治】细菌性肠炎、烂鳃与赤皮。 | 拌饵投喂：每1kg体重，鱼2g。 | 连用3～5日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-shkushen；moa-mbz-2026 2号序号86 |
| 加减消黄散（水产用） | TCM | 否 | 鱼 | 【功能】清热泻火，消肿解毒。【主治】细菌性肠炎、赤皮、出血与烂鳃。 | 拌饵投喂，治疗，一次量，每1kg体重，鱼0.2g，一日2次，连用5～7日；预防，每1kg体重，鱼0.1g，连用2日，每月用药1～2次。 | 见用法用量（原文按治疗、预防分别写明） | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-jjxh；moa-mbz-2026 2号序号90 |
| 地锦鹤草散 | TCM | 否 | 鱼 | 【功能】清热解毒，止血止痢。【主治】烂鳃、赤皮、肠炎、白头白嘴等细菌性疾病。 | 拌饵投喂：每1kg体重，鱼0.5～1g，连用3～5日。预防，疾病流行季节拌饵投喂，每1kg体重，鱼，0.5g，隔15日重复投喂1次。 | 见用法用量（原文按治疗、预防分别写明） | 标准未列 | 标准未列 | koi-vstd-djhc；moa-mbz-2026 2号序号93 |
| 板蓝根末 | TCM | 否 | 鱼 | 【功能】清热，解毒，凉血。【主治】细菌性肠炎、烂鳃和败血症。 | 拌饵投喂，每1kg体重，鱼0.5～1g。 | 连用3～5日。 | 标准未列 | 标准未列 | koi-vstd-blgm；moa-mbz-2026 2号序号101 |
| 青板黄柏散 | TCM | 否 | 鱼 | 【功能】清热解毒。【主治】细菌性败血症、肠炎、烂鳃、竖鳞与腐皮。 | 拌饵投喂：每1kg体重，鱼0.3g。 | 连用3～5日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-qbhb；moa-mbz-2026 2号序号105 |
| 蒲甘散 | TCM | 否 | 鱼 | 【功能】清热解毒。【主治】细菌感染引起的败血症、肠炎、烂鳃、竖鳞与腐皮。 | 拌饵投喂，每1kg体重，鱼0.3g。 | 连用5日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-pugan；moa-mbz-2026 2号序号118 |

（大黄末（兽药典2020年版，明白纸序号69）与大黄末（水产用）（序号75）是两个不同的批准品种，分别写。大黄末原文主治和用法用量前半为畜禽内容，以“……”省略，只保留鱼的部分；原文写作“烂腮”。注意事项列统一写法：说明书范本 / 兽药典说明书有【不良反应】的逐字照抄，有【注意事项】的跟在后面；地锦鹤草散、板蓝根末取自兽药国家标准，标准没有这两项，写“标准未列”。）

columnaris 不列的药：

| 药名 | 原文要点 | 不列理由 |
|---|---|---|
| 氟甲喹粉 | “鱼气单胞菌引起的多种细菌性疾病。如疖疮病、竖鳞、红点、烂鳃……” | 烂鳃被限定为气单胞菌引起，不是柱状黄杆菌 |
| 溴氯海因粉（水产用） | “由弧菌、嗜水气单胞菌、爱德华氏菌等引起的出血、烂鳃、腐皮、肠炎” | 烂鳃归因于点名的其他细菌（带“等”），保守不列，见 Concerns |
| 高碘酸钠溶液（水产用） | “由弧菌、嗜水气单胞菌、爱德华氏菌等引起的出血、烂鳃、腹水……” | 同上 |
| 氟苯尼考粉（水产用） | 明白纸2号序号2 代码 A（兽药典2020年版）；兽药国家标准“氟苯尼考粉（CVP2020-1)”【作用与用途】“酰胺醇类抗生素。用于巴氏杆菌和大肠埃希菌感染。” | 按代码 A 取兽药典原文，未写烂鳃，不列。另：农业部公告第1435号水产用说明书【适应证】写有“烂鳃病”，与兽药典原文不一致，见第7节 |
| 氟苯尼考注射液 | 【作用与用途】“用于巴氏杆菌和大肠埃希菌感染” | 未写烂鳃 |
| 甲砜霉素粉 | “鱼类细菌性疾病”（病原知识库第6节） | 未写烂鳃 |
| 大黄解毒散、大黄侧柏叶合剂、板蓝根大黄散、双黄白头翁散、青连白贯散、青莲散、苍术香连散（水产用）、石知散（水产用）、根莲解毒散、清健散 | 主治分别为败血症 / 肠炎 / 赤皮 / 打印 / 烂尾等（本轮逐份读过说明书或标准原文） | 未写烂鳃 |
| 香连溶液、芪翁黄柏散 | 病原知识库第6节：淡水鱼细菌性败血症；预防淡水鱼肠炎 | 未写烂鳃（本轮未重读） |
| 三氯异氰脲酸粉、苯扎溴铵溶液、次氯酸钠溶液、复合碘溶液、戊二醛苯扎溴铵溶液 | 病原知识库第6节：只写“细菌性疾病/细菌性感染”或“消毒” | 未写烂鳃（本轮下载的三份 PDF 文字层是乱码，未重读） |

### lepidorthosis 竖鳞病（4 味）

| 药名 | 类型 | 处方药 | 适用对象原文 | 适应证原文 | 用法用量原文 | 疗程 | 不能用于 | 注意事项 | 出处 |
|---|---|---|---|---|---|---|---|---|---|
| 复方磺胺二甲嘧啶粉（水产用） | CHEMICAL | 是 | 鱼 | 磺胺类抗菌药。用于治疗水产养殖动物由嗜水气单胞菌、温和气单胞菌等引起的赤鳍、疖疮、赤皮、肠炎、溃疡、竖鳞等疾病。 | 以本品计。拌饵投喂：一次量，每1kg体重，鱼1.5g。 | 一日2次，连用6日。 | 标准未列 | 不良反应：体弱、幼小的鱼大量及长期给药时可能对肝、肾功能造成损害。肝脏病变、肾脏病变的水生动物慎用；为减轻对肾脏的毒性，建议与NaHCO₃合用。 | vstd-sm2-tmp；moa-mbz-2026 2号序号13 |
| 氟甲喹粉 | CHEMICAL | 是 | 鱼 | 抗菌药。主要用于革兰氏阴性菌所引起的急性消化道及呼吸道感染；鱼气单胞菌引起的多种细菌性疾病。如疖疮病、竖鳞、红点、烂鳃、烂尾、溃疡等。 | 以氟甲喹计。拌饵投喂：每1kg体重，鱼25～50mg。 | 一日1次，连用3～5日。 | 标准未列 | 本品的水溶液遇光易变色分解，应避光保存。 | vstd-flumequine；moa-mbz-2026 2号序号4 |
| 青板黄柏散 | TCM | 否 | 鱼 | 【功能】清热解毒。【主治】细菌性败血症、肠炎、烂鳃、竖鳞与腐皮。 | 拌饵投喂：每1kg体重，鱼0.3g。 | 连用3～5日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-qbhb；moa-mbz-2026 2号序号105 |
| 蒲甘散 | TCM | 否 | 鱼 | 【功能】清热解毒。【主治】细菌感染引起的败血症、肠炎、烂鳃、竖鳞与腐皮。 | 拌饵投喂，每1kg体重，鱼0.3g。 | 连用5日。 | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-pugan；moa-mbz-2026 2号序号118 |

### saprolegnia 水霉病（1 味）

| 药名 | 类型 | 处方药 | 适用对象原文 | 适应证原文 | 用法用量原文 | 疗程 | 不能用于 | 注意事项 | 出处 |
|---|---|---|---|---|---|---|---|---|---|
| 五倍子末 | TCM | 否 | 水产动物 | 【功能】敛疮止血。【主治】水产动物水霉病、鳃霉病。 | 拌饵投喂：每1kg体重，水产动物0.1～0.2g，每日3次，连用5～7日。泼洒：每1m³水体，水产动物0.3g，每日1次，连用2日。浸浴：每1m³水体，水产动物2～4g，浸30分钟。 | 见用法用量（原文按用法分别写明） | 说明书范本未列 | 【不良反应】按规定剂量使用，暂未见不良反应。 | koi-vsms-wubeizi；moa-mbz-2026 2号序号87 |

saprolegnia 不列：复方甲霜灵粉（明白纸2号序号14，C2505，适用“淡水鱼”）——国家兽药基础数据库“兽药国家标准数据”“国内兽药说明书数据”均检索不到（round 1 又在兽药国家标准数据检索“甲霜灵”，0 条）；网上检索“农业部公告第2505号 复方甲霜灵粉”也没有找到公告原文。无法核对适应证是否为水霉病，按“查不到原文不列”。

### 禁用药核对

第4节所列 23 味（argulus 5 + columnaris 15 + lepidorthosis 新增 2 味〔青板黄柏散、蒲甘散与 columnaris 重复〕+ saprolegnia 1）逐个对照公告第250号 21 项和明白纸1号“停止使用的兽药”（洛美沙星、培氟沙星、氧氟沙星、诺氟沙星；喹乙醇、氨苯胂酸、洛克沙胂），均不在其中；全部在明白纸2号“已批准的水产养殖用兽药”清单内（序号见各行）。

## 5 风险规则

规则只写有合格出处的温度段（R11 列举的出处，以及 2026-11-28 用户裁定新增的 FAO 水生动物病害技术文件；教科书不算）。`stressors` 只写出处点名了具体水质指标、且能对上看板指标 key 的，每项带摘句和位置；出处只泛称“水质差”的不扩写成具体指标。

| 规则 id | 条目 id | 高发温度下限 ℃ | 上限 ℃ | 相关水质指标（stressors） | 温度段出处（摘句 + 位置） | 相关指标出处 |
|---|---|---|---|---|---|---|
| khv-temp | khv | 16 | 29 | （空） | koi-woah-khv §2.3.5 Environmental factors：“occurring mainly between 16 and 29°C” | WOAH 原文只写“stress factors (e.g. transportation, spawning, poor water quality)”，没有点名具体指标 → 留空 |
| svc-temp | svc | 11 | 17 | （空） | koi-woah-svc §2.3.5 Environmental factors：“generally occur between 11 and 17°C” | 原文只提越冬后体况差、运输应激，没有水质指标 → 留空 |
| cev-temp | cev | 12 | 25 | （空） | koi-zawisza-2024 §1 Introduction：“water temperature is between 12°C and 25°C” | 未找到点名水质指标的出处 → 留空 |
| columnaris-temp | columnaris | 20 | （不设） | nitrite | koi-fao-ac264e 第6章 Bacterial gill rot, Epidemic situation：“begins to occur when the water temperature is above 20°C” | nitrite：koi-declercq-2013 §6.1 Preventive measures：“High nitrite levels and organic load can stimulate the adherence capacity” |
| ich-temp | ich | 15 | 25 | （空） | koi-fao-ac264e 第6章 Ichthyophthiriasis, Epidemic situation：“optimum water temperature for the proliferation of the parasite is 15–25°C” | 原文只写高密度、越冬池，不是水质指标 → 留空 |
| trichodina-temp | trichodina | 20 | 28 | （空） | koi-fao-ac264e 第6章 Trichodinasis, Pathogen：“optimum temperature for the reproduction of Trichodina is 20–28°C” | 原文只写“poor water quality and high fish density”，不扩写 → 留空 |
| dactylogyrus-temp | dactylogyrus | 20 | 25 | （空） | koi-fao-ac264e 第6章 Dactylogyrosis, Epidemic situation：“optimum temperature for the parasite is 20–25°C” | 原文没有水质指标 → 留空 |
| lernaea-temp | lernaea | 15 | 33 | （空） | koi-fao-ac264e 第6章 Lernaesis, Epidemic situation：“(when the water temperature is 15–33°C)” | 原文没有水质指标 → 留空 |
| argulus-temp | argulus | 20 | 28 | （空） | koi-fao-v9551e §18.4 Life cycle and biology：“peaked in the summer months at ambient water temperatures of 20–28°C” | 原文没有水质指标 → 留空 |

各规则说明：

- columnaris：FAO 原文同一句前半为“It seldom appears when the water temperature is below 15°C”，后半为“begins to occur when the water temperature is above 20°C”；下一句为“Its optimum temperature range is 28–35°C”。本表取“above 20°C”作下限，不设上限（28–35℃是“optimum temperature range”，原文没说高于35℃就不发）；没用协调者提示的 15℃，因为原文 15℃ 是“很少出现”的界线，20℃ 才是“开始出现”。该节病原写作 Myxococcus piscicolus（柱状黄杆菌旧名），宿主含 common carp。
- columnaris 的 stressors 只写 nitrite。koi-declercq-2013 §4 写的是“survival of the fish exposed to F. columnare significantly increased as unionized ammonia concentrations increased”（非离子氨升高反而存活率上升），**所以不写 nh3**。§6.1 提到“ammonia levels”与暴发相关，但没有说是总氨还是非离子氨、也没有说方向，不扩写成 tan。原文的有机负荷、盐度（盐度升高死亡率下降）对不上胁迫指标，不写。
- ich：原文是寄生虫“增殖最适温度”，下一句为“Therefore, early winter and late spring are its prevalent seasons”，按高发温度段采用。
- trichodina：原文是“繁殖最适温度”，写在 Pathogen 段，不在 Epidemic situation 段；按用户“FAO 给出温度段即可”的裁定采用，在此注明。
- dactylogyrus：该节点名 Dactylogyrus vastator 寄生于 common carp 鳃丝。gyrodactylus 在该章没有温度，不写。
- lernaea：原文为长江流域流行季节（4–10月）对应的水温；该节点名 Lernaea cyprinacea 寄生于 common carp。
- argulus：原文为以色列 A. japonicus 的观察；同节另写南部非洲水库在冬季 8–13℃ 也有极重感染（原文注明鱼可能处于应激），本表只取 20–28℃。

**没有写规则的条目及原因：**

| 条目 | 原因 |
|---|---|
| aeromonas、veronii | koi-fao-ac264e 的“Hemorrhagic septicemia”（27℃以上高发）病原是 Reovirus（草鱼出血病），不是气单胞菌，不能套用；病原知识库温区来自 `user-water` / `user-disease`，不能单独作出处；未找到其他合格出处 |
| chilodonella、gyrodactylus、myxozoa | koi-fao-ac264e 对应章节没有温度；未找到其他合格出处 |
| saprolegnia、lepidorthosis | koi-fao-ac264e 对应章节没有温度（Saprolegniasis 写“year-round”）；未找到其他合格出处 |

## 6 出处

已在病原知识库里的出处沿用原 id（`moa-mbz-2026`、`moa-gg250`、`ivdc-vdb`、`ivdc-sms`、`vstd-*`），不重复登记。下表是锦鲤文件新增的出处（`koi-` 开头）。ivdc PDF 网址前缀 `http://vdts.ivdc.org.cn:8099/cxPDF/`，中文路径需 URL 编码；“说明书范本”= 国家兽药基础数据库“国内兽药说明书数据”。

| id | 标题 | 定位 | 网址 |
|---|---|---|---|
| koi-woah-khv | WOAH Manual of Diagnostic Tests for Aquatic Animals, Chapter 2.3.6 Infection with koi herpesvirus（页脚“OIE Aquatic Manual 2022”） | §2.2.1、§2.2.3、§2.3.1–2.3.5、§2.4.1、§2.4.2、§2.4.7 | https://www.woah.org/fileadmin/Home/fr/Health_standards/aahm/current/2.3.06_KHV.pdf |
| koi-woah-svc | WOAH Manual of Diagnostic Tests for Aquatic Animals, Chapter 2.3.9 Infection with spring viraemia of carp virus（页脚“WOAH Aquatic Manual 2023”） | §2.2.1、§2.3.2、§2.3.3、§2.3.5、§2.4.1、§2.4.2、§2.4.7 | https://www.woah.org/fileadmin/Home/fr/Health_standards/aahm/current/2.3.09_SVC.pdf |
| koi-zawisza-2024 | Zawisza M, Rebl A, Teitge F, et al. Stressing out—carp edema virus induces stress and modulates immune response in common carp. Frontiers in Immunology, 2024, 15:1350197. doi:10.3389/fimmu.2024.1350197（同行评议） | §1 Introduction（温度段引自 Miyazaki 2005、Lewisch 2015；症状）；§3 Results | https://pmc.ncbi.nlm.nih.gov/articles/PMC10991768 |
| koi-moa-gg573 | 农业农村部公告第573号《一、二、三类动物疫病病种名录》 | 二类动物疫病“鱼类病（11种）”：鲤春病毒血症、锦鲤疱疹病毒病、鲤浮肿病等；三类“鱼类病（11种）”：小瓜虫病、粘孢子虫病、三代虫病、指环虫病等；2022-06-23 生效 | https://www.moa.gov.cn/govpublic/xmsyj/202206/t20220629_6403635.htm |
| koi-aepl-2021 | 《中华人民共和国动物防疫法》（2021年1月22日第二次修订，2021年5月1日起施行） | 第三条（动物定义）、第三十一条（疫情报告） | https://www.xinhuanet.com/legal/2021-01/23/c_1127015298.htm |
| koi-declercq-2013 | Declercq AM, Haesebrouck F, Van den Broeck W, Bossier P, Decostere A. Columnaris disease in fish: a review with emphasis on bacterium-host interactions. Veterinary Research, 2013, 44:27. doi:10.1186/1297-9716-44-27（同行评议） | §1.3 Epidemiology；§4 Importance of environmental factors；§6.1 Preventive measures；Figure 6 | https://pmc.ncbi.nlm.nih.gov/articles/PMC3648355 |
| koi-fao-ac264e | Integrated Fish Farming in China, Chapter 6 Main Fish Diseases and Their Control（Li Shaoqi），FAO 文献库 AC264E | Bacterial gill rot、Ichthyophthiriasis、Trichodinasis、Dactylogyrosis、Lernaesis、Vertical scale disease、Saprolegniasis 各节 | https://www.fao.org/4/AC264E/AC264E07.htm |
| koi-fao-v9551e | Paperna I. Parasites, infections and diseases of fishes in Africa: An update. CIFA Technical Paper 31, FAO, 1996 | §18.4 Argulidae (Branchiura)：Life cycle and biology、Epizootiology、Pathology | https://www.fao.org/4/v9551e/V9551E19.htm |
| koi-vstd-ffbnk-cvp | 氟苯尼考粉（CVP2020-1）（兽药国家标准，《中国兽药典》2020年版） | 【作用与用途】 | `兽药国家标准20211203145401/氟苯尼考粉（CVP2020-1).pdf` |
| koi-vsms-fbnk-1435 | 氟苯尼考粉（水产用）说明书（农业部公告第1435号），兽用处方药（只用于第4节不列说明，不作用药依据） | 【适应证】 | `国内兽药说明书/504003/氟苯尼考粉说明书-农业部公告第1435号.pdf` |
| koi-vsms-wubeizi | 五倍子末说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】【不良反应】 | `国内兽药说明书/1585/五倍子末（2017年版兽药质量标准）.pdf` |
| koi-vsms-dahuangmo-cvp | 大黄末说明书（2020年版中国兽药典） | 【主治】【用法与用量】【注意事项】 | `国内兽药说明书20210630084509/大黄末说明书（2020年版中国兽药典）.pdf` |
| koi-vsms-dahuangmo-sc | 大黄末（水产用）说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/1388/大黄末（水产用）（2017年版兽药质量标准）.pdf` |
| koi-vsms-dhqy-cvp | 大黄芩鱼散说明书（2020年版中国兽药典） | 【功能】【主治】【用法与用量】【注意事项】 | `国内兽药说明书20210630084509/大黄芩鱼散说明书（2020年版中国兽药典）.pdf` |
| koi-vsms-cmsh-cvp | 穿梅三黄散说明书（2020年版中国兽药典） | 【功能】【主治】【用法与用量】【注意事项】 | `国内兽药说明书20210630084509/穿梅三黄散说明书（2020年版中国兽药典）.pdf` |
| koi-vsms-dhql | 大黄芩蓝散说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/1389/大黄芩蓝散（2017年版兽药质量标准）.pdf` |
| koi-vsms-dhwbz | 大黄五倍子散说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/1387/大黄五倍子散（2017年版兽药质量标准）.pdf` |
| koi-vsms-sanhuang-sc | 三黄散（水产用）说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/2136/三黄散（水产用）（2017年版兽药质量标准）.pdf` |
| koi-vsms-sqwh | 山青五黄散说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/1394/山青五黄散（2017年版兽药质量标准）.pdf` |
| koi-vsms-shkushen | 双黄苦参散说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/2091/双黄苦参散（2017年版兽药质量标准）.pdf` |
| koi-vsms-jjxh | 加减消黄散（水产用）说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/2068/加减消黄散（水产用）（2017年版兽药质量标准）.pdf` |
| koi-vsms-qbhb | 青板黄柏散说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/2023/青板黄柏散（2017年版兽药质量标准）.pdf` |
| koi-vsms-pugan | 蒲甘散说明书（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `国内兽药说明书/1804/蒲甘散（2017年版兽药质量标准）.pdf` |
| koi-vstd-djhc | 地锦鹤草散（兽药国家标准，2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `兽药国家标准/256/中药标准_部分218.pdf` |
| koi-vstd-blgm | 板蓝根末（2017年版兽药质量标准） | 【功能】【主治】【用法与用量】 | `兽药国家标准/554/中药标准_部分282.pdf` |

沿用的已有出处（定位见 `PATHOGEN_DRUG_TABLE_20261128.md` 第1节）：moa-mbz-2026（明白纸2026年1/2/3号，sha256 f186ae99…b645b494，本轮重新下载核对一致）、moa-gg250、ivdc-vdb、ivdc-sms、vstd-phoxim、vstd-trichlorfon-sol、vstd-trichlorfon-pow、vstd-fenvalerate、vstd-deltamethrin、vstd-beta-cypermethrin、vstd-enrofloxacin、vstd-sm2-tmp、vstd-flumequine、vstd-vac-ah，以及 9 条引用条目 basis 里的其他 vstd-* / vsms-* / moa-gg804。

## 7 本表裁定与待用户确认（Concerns）

1. **细菌性烂鳃病按病名收药（用户已裁定 2026-11-28）**：原文主治写“烂鳃”的列（15 味），原文把烂鳃归于其他病原的不列（氟甲喹、溴氯海因、高碘酸钠）。
2. **氟苯尼考粉（水产用）不列**：明白纸代码 A 对应的兽药典2020年版原文（氟苯尼考粉 CVP2020-1）作用与用途只写“用于巴氏杆菌和大肠埃希菌感染”，没有烂鳃；公告第1435号水产用说明书写了“烂鳃病”。两份原文不一致，按审查意见以代码 A 的兽药典原文为准，不列。若用户认为应以水产用说明书为准，可加回。
3. **风险规则 9 条**：其中 6 条出自 FAO 技术文件（用户已裁定可用）。trichodina 的温度段原文是“繁殖最适温度”，ich 是“增殖最适温度”，不是直接的“发病温度”，已在第5节注明。stressors 只有 columnaris 的 nitrite 一项；其余出处都没有点名能对上看板 key 的水质指标。
4. **columnaris 下限取 20℃**，不是 15℃（理由见第5节）。
5. **鱼波豆虫病不上**；**复方甲霜灵粉** round 1 再查仍取不到原文，不列。
6. **上报提示**：法条原文没有“（渔业）”二字，按法条写；“疑似时请先报告，不要自行用药，不要转移鱼和水”沿用设计稿 R6 的提示。aeromonas 也用这句（不要自行用药，与“须执业兽医诊断后用药”一致）。
7. **veronii**：维氏气单胞菌同样可能引起淡水鱼败血症，但用户只裁定给 aeromonas 加上报提示，veronii 未加。
8. **cev 症状**：审查意见认为“昏迷样”是我加的。实际 koi-zawisza-2024 §1 Introduction 原文有“coma-like behavior in affected fish”。按要求已删去“昏迷样”三个字，改写成原文描述“侧躺、对刺激反应差”，并改正出处位置。
9. **khv 继发感染**：审查意见要求“原文没说就删”。实际 WOAH §2.3.1 原文有“Secondary and concomitant bacterial or parasitic infections are commonly seen in diseased carp”，所以保留并加了原文摘句；同时按 §2.3.3 补上外寄生虫（单殖吸虫）合并感染的说法。
10. 新条目“怎么确认”里标“通用做法”的句子（columnaris、lepidorthosis、saprolegnia、cev、argulus）没有逐字出处，只是“请专业人员检查”这类通用说法。
11. 水霉归 `fungus`（实为卵菌）。
