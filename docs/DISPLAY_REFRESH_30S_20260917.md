# 后台与大屏30秒刷新

用户要求将温湿度卡片显示的30分钟更新改为30秒。

## 根因与修改边界

- 后台App.tsx原本每30秒调用loadSnapshot；TelemetryExplorer接收新snapshot，无独立30分钟定时器。
- 大屏客户端此前按指标display_interval_seconds分组定时，土壤温湿度定义为1800秒。
- 大屏改为refreshSeconds=30的真实REST轮询，仍保留WebSocket更快触发更新，分组最多12指标。
- 卡片改为“刷新周期30秒”，小于60秒的间隔不再四舍五入显示为1分钟。
- 后台最新数据页明确显示“页面每30秒自动刷新”；历史查询仍由用户指定范围查询，不自动改动历史窗口。
- 不改设备10秒采集/约30秒分批上传，不改协议字典的建议采样周期、单位、历史数据或设备密码。
- 仅对已知每30秒上传的yangjiang_field_01真实温湿度，超过90秒未更新标为数据过期。
  不对其他不同采样周期的基地用页面轮询间隔冒充其采样间隔。

## 验证

- verify-refresh30.mjs：用1800秒指标元数据验证实际30秒查询、下一轮调度和停止清理。
- 动态基地/分页/水产共享DOM回归通过。
- 后台App.refresh及TelemetryExplorer共19项测试通过，TypeScript和API生产构建通过。
- 线上大屏实际显示两项指标均为“刷新周期30秒”。
- 线上后台实际显示30秒自动刷新说明。
- 验收时两端最新采样仍为2026-09-16 23:57:13（America/New_York），温度32.2、湿度100。
  没有制造新的采样时间；这是仍需排查设备持续运行/联网的独立现象，不宣称本次刷新修复恢复上传。

## 发布

网站ECS，仅修改screen/app.js、screen/huahai-dashboard-client.js、screen/index.html脚本版本，
以及后台静态构建入口与新哈希资产。保留原HTML其他修改、旧哈希资产、Nginx和访问口令。
备份：/data/backups/huahai-refresh30-20260917。
screen app SHA256：323f9bc7cef18433b413109d833bbf3d1a4933cc16ed6f689f9083afe36ef886。
screen client SHA256：0eef4b6eef5bd2256cc37f125bf91a2eac384ed5ef1e6a1a1c19cf589d1819bb。
版本参数：20260917-refresh30。后台JS：index-BhJGfSZs.js。
前端包SHA256：dafb33493d21aa4786f6ab6f08059ab3728da29be39fbbff65ca9ae1223b40b7。
部署脚本scripts/deploy_refresh30.py返回REFRESH30_DEPLOYED_SCREEN_AND_ADMIN。
本地提交不等同Git远程push/CI；本次未推送。
