# 平台线上源码基线（截至 2026-11-16）

本分支 `claude/platform-live-20261116` 把线上实际运行的 API、管理后台网页和数据库结构收回 git，作为后续合并与优化的唯一起点。分支起点是工作区快照提交 `ad1e912`（11-06 之后全部未提交改动），在其上用线上源码覆盖。

## 各部分来源与核验

| 部分 | 线上状态 | 本分支来源 | 核验 |
|---|---|---|---|
| 管理 API（huahai-iot-admin.service） | 2026-11-16 塘图 v7 发布，服务器 `/opt/huahai-iot-releases/farm-20261116-pond-map-v7-api/platform/src` | `.local/pond-map-fix-20261116/backend/src` | 279 个文件与 `backend/SOURCE-FREEZE.json`（freeze `094b0ff1…`）逐字节一致 |
| 管理后台网页 | 2026-11-15 `r2d-entry-state`，入口 `index-DWOCWq7K.js` | `.local/user-system-release-20261114/web/r2d-entry-state/admin-web` | `src/` 464 个文件与 `SEALED_SOURCE_SNAPSHOT.json` 逐字节一致；package.json 等构建配置同目录复制 |
| 数据库结构 | 11-14 安装前生产 schema（PG 16.15）+ 11-15 安装的人员系统 7 组 SQL；11-16 塘图发布未改结构 | `sql/baseline/live_schema_before_20261114.sql`（pg_dump schema-only，无业务数据、无密码）；`sql/baseline/user_system_20261115/`（含 down 文件） | 7 组 up/down 共 14 个文件与 `backend/CANDIDATE_INVENTORY.json` SHA 一致；安装顺序：175→176→177→178→030→180→179 |

## 尚未纳入 / 已知差异

- **其他线上进程不是同一份源码**：塘图 worker（264 文件，`farm-20261116-pond-map-v7-worker`）、MQTT 收数与通道 worker 等仍运行各自更早的发布目录，本分支未逐一还原。
- **工作区独有、未上线的改动**仍在快照提交 `ad1e912` 中，被本分支覆盖掉的包括：`nutrient_risk.py`（氮磷风险本地候选）、`history_projection_worker.py`、`quality_report_labels.py`，以及 168 个文件的内容差异。需在后续按功能逐个重新合入，不能整体覆盖。
- `tests/`、`sql/postgresql/` 旧迁移、`deploy/`、`docs/` 仍是工作区版本，测试未在本分支整体重跑，可能与线上源码不一致。
- 设备中心（`.local/device-center-20261115`）未部署，未纳入。
- 小程序在独立仓库 `huahai-iot-miniapp`，线上 0.3.13 基线见该仓库分支 `claude/mini-live-baseline-0313`、标签 `v0.3.13-rc.20261115`。

## 后续规则

- 以本分支为基线开发；`.local` 只放证据，不再作为源码来源。
- 每次部署前在 git 提交并打标签，发布记录写明提交 SHA。部署、数据库变更仍需用户逐次授权。
