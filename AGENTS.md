# 本地预警规则中心

## 0. 先判档

每个任务先按 `docs/operations/release-tiers.md` 判 L0 / L1 / L2，并在 PR 里写明；拿不准往高一档。main 等于线上：分支开发 → PR → CI 通过 → 合并 main → 只从 main HEAD 发布，发布前确认线上 RELEASE-SHA 是 main HEAD 的祖先。审查要点见根目录 `REVIEW.md`。

- **L0**（只改文案/样式/图片/文档，≤10 个文件，不新增代码文件，不碰 L2 路径）：不审查，CI 通过即合并；用户已说上线就直接发布。
- **L1**（普通功能和修复）：一轮审查（只看主要功能和权限安全），只跑相关测试；用户已说上线就发布，否则先问。
- **L2**（`sql/`、`deploy/`、权限/IAM/登录/鉴权、MQTT/网关/`firmware/`、给真人发消息的通知、依赖、`.github/`、`scripts/ci/`、`scripts/release/`、流程规则文件）：深度 + 安全审查最多 3 轮；合并前、执行迁移或改 nginx 前都要用户明确同意；迁移写清回退方式和备份。

Avoid unnecessary secondary labels and descriptions. Let the layout do the explaining

- 只在本工作区和专用本地测试库开发、验证；未经明确授权，不上线或修改原系统。
- 界面使用中文，复用农业与科技主题；关键状态和操作保持清楚，详细依据按需展开。
- 已确认的业务规则以设计和接口文档为准，未明确的业务规则先向用户核实。
- 自动测试、数据库演练、实际界面、真实微信收件和现场设备验收分别记录，不相互替代。
