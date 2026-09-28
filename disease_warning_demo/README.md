# 华海水产与种植病害预警本地 DEMO

本目录实现《三阶段实施路线与DEMO验收范围》的前两阶段：国家标准条款预警、病害环境线索、可重复模拟、事件确认、巡检任务和导出。服务只监听本机回环地址；测试数据统一标记 `TEST_GENERATOR` 和 `TEST_ONLY`。

## 启动

在本检出目录运行：

```bash
./scripts/run_disease_warning_demo.sh
```

浏览器打开 <http://127.0.0.1:8769/>。脚本优先使用当前目录的 `.venv`，也可复用相邻 `huahai-iot-platform-base-screens/.venv`。若两者均不存在，可设置 `HUAI_DISEASE_DEMO_PYTHON` 指向已安装项目运行依赖的 Python。改端口用 `HUAI_DISEASE_DEMO_PORT=8770`。

**新版大屏**的本地预览位于 <http://127.0.0.1:4174/command-preview.html?scope=base>，使用管理后台的 `CommandScreen` 组件。右侧“告警与处置”包含独立的病害演示摘要；点“查看预警详情”进入同屏详情。模拟事件不计入当前基地顶部的待处置数。此前误用的旧版 `/screen/` 本地地址只作重定向；正式发布的新版 `/screens/overview` 与 `/screens/base/...` 不会连接观看者本机端口。

现有后台“水产预警”保留规则编辑与共享水产演示。本地还可预览病害场景控制组件：

```bash
cd admin-web
VITE_ADMIN_MODE=demo VITE_DISEASE_DEMO_PREVIEW=1 npm run dev -- --host 127.0.0.1 --port 4174
```

打开 <http://127.0.0.1:4174/disease-preview.html>。页面调用 Vite 同源代理下的本地 `/api/state`，可以选水产／种植场景、设随机种子、逐小时推进，并让本地大屏读取相同状态。此本地服务仍是单机内存回放。

生产后台/大屏接入的代码候选见 [`docs/DISEASE_DEMO_PRODUCTION_CANDIDATE.md`](../docs/DISEASE_DEMO_PRODUCTION_CANDIDATE.md)：使用受保护同源 API 和独立 TEST_ONLY PostgreSQL 表，不请求观看者的 `127.0.0.1:8769`，不写真实遥测或 `alerts`。生产功能默认关闭，需独立迁移、API 发布和静态包发布后再启用；当前文档不表示这些步骤已在线执行。

自测：

```bash
python -m pytest -q tests/test_disease_warning_demo.py
```

运行中选择业务板块和场景，载入后逐小时推进或自动播放。异常事件会生成巡检任务；可以确认事件并填写处理结果。右上角导出本次完整模拟数据、规则结果、事件及审计记录。服务器内存中只有当前一轮演示，重启后从基线重新开始；使用相同场景和随机种子可再次生成相同传感序列。

## 首批规则与依据

- 水产：GB 11607-1989《渔业水质标准》第3.1节表1项目4、5。淡水 pH 6.5–8.5；溶氧连续24小时中16小时以上高于5 mg/L，其他时间不低于3 mg/L。海水pH规则引擎也支持7.0–8.5，但当前界面中的鲤鱼案例只使用淡水配置。[生态环境部原文](https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/shjbh/shjzlbz/199003/W020061027513493926084.pdf)。
- 种植：GB 5084-2021《农田灌溉水质标准》第4.1.1节表1项目1、2。演示检查灌溉用水 pH 5.5–8.5及水温不高于35℃，不将冠层温度或土壤pH误用为灌溉水检测。[生态环境部原文](https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/shjbh/shjzlbz/202102/W020230908393378970360.pdf)。

这两套标准都只实现了部分条款。页面显示的是“本次所展示条款”的判定，不能作为全部项目符合性结论。鱼塘溶氧的24小时演示使用每小时读数在随后一小时恒定的模拟假设；真实按小时采样不能证明连续时间的合规情况。

## 病害环境线索

- 鲤鱼 KHV：水温窗口结合演示病原检测结果；仅温度处于窗口时保持“关注”，不判定病毒已存在。[WOAH手册](https://www.woah.org/fileadmin/Home/eng/Health_standards/aahm/current/chapitre_koi_herpesvirus.pdf)。
- 鳃部寄生虫：镜检模拟检出后生成调查任务；低氧仅作为宿主胁迫线索，不宣称能看到虫卵或判定虫种。[Buchmann综述](https://www.cambridge.org/core/journals/parasitology/article/control-of-parasitic-diseases-in-aquaculture/4A4DC7D211EE76852D5414CFC02E0CB3)。
- 番茄细菌性斑点病：暖湿条件为研究线索；20–32℃及6小时叶面湿润是本地DEMO参数，用来测试系统响应，不是国家标准或经验证的病害阈值。[UC IPM](https://ipm.ucanr.edu/agriculture/tomato/bacterial-spot/)。
- 番茄黄化曲叶病毒：粉虱计数、带毒/植株检测及苗源是传播线索；5只/板是DEMO参数，不是通用感染阈值。[UC IPM](https://ipm.ucanr.edu/agriculture/tomato/tomato-yellow-leaf-curl/)。

病害模块输出等级、触发证据和巡检建议；`probability` 保持 `null`。当前解释由确定性模板生成，保留以后替换为经审核知识和模型服务的接口。项目没有为这些病种取得真实病例校准数据，因此不能声称真实预测准确率。

## DEMO演示路径

1. 水产选择“低氧与pH异常”，前进3小时：出现两条标准条款预警，创建两个复核任务。确认事件，填写一个任务结果；继续推进至第29小时，观察pH先恢复，24小时溶氧窗口随后恢复。
2. 水产选择“模拟病原检出”，前进3小时：KHV从环境关注变为调查建议，仍保留来源和模拟证据标记。
   水产另可选择“模拟寄生虫镜检”，前进2小时，观察虫种复核任务。
3. 种植选择“暖湿与虫情增加”，前进2小时：细菌病环境线索升高、粉虱病毒传播线索为关注；灌溉水两项标准仍符合。
4. 种植选择“灌溉水参数越界”，前进2小时：pH和水温分别违反所展示的标准条款。
5. 任一板块选择“测点故障”：相关规则或病害线索显示数据不足，生成质量事件，不以缺测填0。

## 代码和边界

- `domain.py`：来源标记、标准规则和病害信号。
- `simulation.py`：固定种子和模拟时钟的数据生成。
- `server.py`：本地接口、事件、巡检和审计。
- `static/`：网页操作台。
- `tests/test_disease_warning_demo.py`：规则边界、缺测、分板块、事件闭环和回放验证。

DEMO没有接入正式数据库、物联网设备、短信或真实控制器；后续系统接入时保留 `source_type`、测量时间、质量标记、场景与规则版本，并将事件和任务迁移到持久化存储。第三阶段的模型训练与强化学习尚未实现。
