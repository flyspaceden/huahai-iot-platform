# 水产预警正式浏览器验收

代码版本：54f729ede39046d79909922424b1ed0798c0479e。运行代码与构建未在验收中修改。

部署任务：IoT t-gz06we314bl8um8，退出0；网站通过已审脚本SSH发布。备份两机均为 /data/backups/huahai-aquaculture/20260907T053717Z。部署任务已于 2026-09-07 23:12 UTC 回报最终文件与备份核验通过，未触发回退。

## 正式环境验证

- 用户在 https://iot-admin.huahainongke.com/ 完成admin登录后，主agent在独立Chrome标签接续；没有修改密码、转发凭据或提取会话令牌。
- 武汉两单位、阳江一单位、桂林一单位，共四种鱼，每个五项演示指标；均TEST_GENERATOR / TEST_ONLY。
- 未登录管理接口401，公开POST403；公开投影不含fixture_values或巡检备注。
- 武汉黄鳝唯一写验收对象 aab91f14-513f-498d-9981-4266b55d1b00：
  - 初始v1，active，pH8.3，上限8。
  - 切critical：v2，pH8.4，大屏相同版本/回放/严重状态。
  - 另一旧v1标签提交normal被拒；页面提示版本变化，网站访问日志证实HTTP409，未覆盖v2。
  - 确认演示巡检：v3；大屏出现相同确认时间且仍为严重状态，私有备注未公开。
  - 改上限8.1：v4/规则v2；大屏边界6.5–8.1，触发时刻09:20；后台整页刷新后仍保留。
  - 切recovered：v5；大屏显示已恢复、未登记确认，不要求对已恢复事件再确认。
  - 恢复上限8：v6/规则v3；恢复初始active场景：v7。
- baseline-public.json 与 final-public.json逐单位对比，四单位规则/场景/指标/风险状态/确认状态全部回到原值；其他三单位仍v1。黄鳝版本历史、旧回放和审计保留，不做整库回退。
- 后台跨基地读取与长沙未配置空态正确；原武汉传感器页面20项建档可读，原大屏19项观测翻页及地图放大/复位正常。
- 主验收后台与大屏未发现页面自身JavaScript error；过期标签的409为有意触发的否定验收。

## 证据和边界

同目录 baseline-public.json、final-public.json、http-statuses.txt、public-security-checks.json。后台实际GET/PATCH/scenario/ack为200，旧版本scenario为409。

幂等重放、跨站RLS等由此前真实隔离PostgreSQL集成验证；本次正式Chrome验证版本冲突，没有伪称从浏览器重复构造Idempotency-Key。

当前模块为数据库持久化的规则驱动演示。未启用真实AI模型预测、外部通知或设备控制，也未做实体ED1/传感器验收。

记录时间：2026-09-07T23:11:14.010585+00:00

## 访问入口

- 后台：https://iot-admin.huahainongke.com/ → AI 与控制 → 水产预警。
- 共享大屏：https://huahainongke.com/screen/?alerts=shared 。
- 当前正式代码仍为54f729e；本次记录提交只包含文档，不改变运行代码和构建产物。

## 部署任务最终交叉复核

部署任务明确记录 ACCEPTED（水产演示功能范围）。最终 IoT 校验任务 `t-gz06we4ilo0qk1s` 核对8个源文件、2个配置、021及备份；网站核对12个发布/依赖文件、2个配置、备份与Nginx。两机备份目录中的独立 `acceptance.json` SHA-256为 `fddf4c06ec9675028c8d09b7672809f6189b7da4c550104848099894f16fa612`，IoT归档任务 `t-gz06we4q8h5l1j4`。原state保留APPLIED阶段值以兼容回退脚本，验收结果单独归档。
