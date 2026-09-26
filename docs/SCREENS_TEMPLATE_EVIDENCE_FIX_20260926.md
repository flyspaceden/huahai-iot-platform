# 传感器模板二次审核证据保留修复（2026-09-26）

## 触发与根因

阳江五插针模板草稿首次保存后，补入地址 05 的 CRC 正确现场报文、清理已解决问题并第二次保存时，服务器返回 `DRAFT_EVIDENCE_REMOVAL_FORBIDDEN`。原因不是传感器读数或 CRC：编辑页把前一次 `MANUAL` 核对记录当成可替换字段，从提交的 `evidence` 列表中删除；服务端和数据库要求证据追加、不可移除。最小修复是在再次保存时原样保留所有历史证据，追加新的人工核对记录，不改变后端审计约束。

## 验证、发布与回退

- 回归测试覆盖已存在 PDF 原文证据和上一轮 `MANUAL` 核对记录的草稿再编辑，断言两条旧证据保留且新记录 ID 独立；`SensorTemplateWorkspace.test.tsx` 11 项通过，前端全量 32 文件／225 项通过，TypeScript 与 API 模式生产构建通过。
- 从已上线大屏源码提交 `be24c27` 的独立工作区实施，保持旧中国地图的现有授权发布范围；仅修改 `SensorTemplateWorkspace.tsx` 与其测试。初次两文件发布包预检失败，因为新主 JS 引用新哈希地图/水产 JS 资源，**没有切换线上入口**。重试包显式包含 `index.html` 及三个哈希 JS，预检返回 `DRY_RUN_READY changed_assets=3 map_boundary=preserved`，发布返回 `APPLIED`。
- 网站入口 SHA256 从 `d513f853807b27732ac06f45a7a51067daa796a5039b68fa405bc5c1adc46d3a` 切换到 `7e08b838f1aa96d9a7a669b075f12261b2704b492596c0e1d8a8d98be06ba31b`；旧入口备份 `/var/backups/huahai-sensor-template-evidence-20260926-retry1/index-before.html`。Nginx vhost SHA256 仍为 `f6422bb858fea77156df71dbae4aef9d2de53180663f340f4a8e7b0e874fe673`，地图边界文件仍在；未改 IoT 管理 API、数据库、盒子程序或采样配置。回退脚本为 `scripts/install_sensor_template_evidence_frontend_20260926.sh --rollback`，要求现网入口仍是本版精确 SHA。
- 已登录生产后台中重新打开**原有**五插针四指标草稿，保留原证据并新增地址 05 的现场报文证据，第二次保存成功、草稿 revision 2；样例预览为温度 27.9℃、土壤 EC 0.104 mS/cm、pH 5.1、水分 100%VWC。随后人工确认并发布不可变模板 v2；旧 v1 保留。此处只证明编辑页和模板发布成功，设备应用及实时入库须分别验收。
