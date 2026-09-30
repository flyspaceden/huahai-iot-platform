# 病害演示工作台：预览与正式版一致

此前的本地 command-preview.html 把 127.0.0.1:8769 的完整演示应用嵌进弹窗；正式大屏发布的是另一套简版文本详情，所以两者布局和交互差异很大。正式站点返回 X-Frame-Options: DENY 与 frame-ancestors 'none'，不能通过线上 iframe 复用该页面。

本次前端更新让大屏摘要卡打开原生的三栏工作台。布局和内容结构取自 disease_warning_demo/static：左侧业务板块、场景、种子和回放时钟；中间观测值、时间曲线、标准规则与病害环境线索；右侧事件确认、巡检任务和操作记录。本地预览与正式大屏现在使用同一个 DiseaseDemoWorkbench 组件。大屏选择亮色时保留原白色预览效果；选择暗色时，工作台继承大屏当前主题的背景、面板、边线和文字色。

正式版读取当前授权基地的 /api/iot/admin/v1/disease-demo?station_id=...，并校验返回的基地 ID、TEST_GENERATOR 与 TEST_ONLY 来源。场景载入、推进、事件确认和任务完成使用现有管理 API 的会话、CSRF、If-Match 版本与幂等键；仅平台超级管理员或机构管理员可操作。查看与导出不会写演示记录。演示线索的概率仍标为未校准，不表示感染诊断，也不进入真实遥测、告警数量、地图风险、短信或设备控制。

此更新仅涉及前端静态资源。生产数据库迁移 023、后端功能开关和两侧 Nginx 精确路由沿用已发布版本。发布时应先读取并比对 live index.html、主 JS/CSS、edge map 与 vhost 的 SHA，保留可验证的静态备份；暂存全部新资源并逐项比对构建 manifest，最后原子切换 index.html。若任一线上检查失败，恢复旧 index 并重新核对其 HTTPS 响应 SHA。

验证：CommandDiseasePreview 聚焦测试 6 项通过；新版大屏、后台演示控制相关测试合计 36 项通过；TypeScript 检查、带 VITE_DISEASE_DEMO_ENABLED=1 的 build:api 与 git diff --check 通过。本地 Chrome 宽屏预览已和原完整演示台逐项对照，且实际切换大屏亮／暗外观后检查了工作台两种颜色。线上验收应分别检查平台总屏与一个授权基地屏的完整弹窗及外观跟随、匿名 API 仍为 401/403、登录态操作权限，以及回放状态只写入 TEST_ONLY 演示记录。
