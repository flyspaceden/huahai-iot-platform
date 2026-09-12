# 水产R1与MQTT新基线集成

2026-09-12，代码候选a4cfb09，基线421605b。独立工作树，不包含MQTT工作树两个未跟踪恢复服务文件。

用户恢复水产任务后，MQTT协调者确认没有在执行的云端变更并释放发布协调权。9月12日私网TLS恢复已有验收，但真实DEVICE和公开入口未验收；不重跑证书恢复、MQTT迁移或改变服务环境。

## 合并与审查

仅App导入和Page类型发生冲突，保留MQTT并增加真实养殖配置。API、仓储和Nginx增量合入；独立审查未发现新P1/P2，主审检查共享文件diff。022依赖精确APPLIED 021及其管理权限函数；回退不能破坏021或MQTT。

## 本次验证

- 后端常规全量1088 passed，73 skipped，44.19秒；跳过为独立数据库、Broker/TDengine和离线wheel等环境条件。
- 随后独立PostgreSQL专项33 passed，40.04秒：022完整链及保留回退、MQTT全局001–022加mqtt001–006迁移、存储、管理与审批。不是把73跳过全部宣称已补齐。
- 前端157 passed，API生产构建通过；大屏7个verify脚本通过；git diff --check通过。
- 此处是本地集成证据，尚无本候选正式网站浏览器验收。

## 发布候选

工件目录：/Users/jamesheden/Documents/Codex/2026-09-12/huahai-aquaculture-r1-a4cfb09。
包含candidate-manifest.json、candidate.tar.gz、shared-files.diff。manifest的integration_base_sha256是本地基线，仅用于比对，不能替代线上前置proof。线上由多个已验增量组成，不存在一个统一git SHA可替代逐文件验证。

部署负责人正在核对线上共享文件、Nginx、022状态、部署锁及健康。仅按已审增量发布，先备份并核验021，再后端022/API、代理和前端。不得同步整个工作树。完成正式登录、权限、草稿、原演示及MQTT健康复测后才记录上线。

R1始终DRAFT、ingress.verified=false，不触发真实通知或设备动作。本记录不声明已部署。
