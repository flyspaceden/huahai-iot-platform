# 病害预警演示接入候选

状态：本地实现候选，未发布、未应用数据库迁移、未修改线上配置。

本地验证：35 项新版大屏/后台前端测试通过，TypeScript 检查与带 `VITE_DISEASE_DEMO_ENABLED=1` 的 `build:api` 通过；相关 Python 回归 37 项通过、2 项因缺少隔离测试库配置而跳过。独立 Postgres 16.15 临时容器中完整执行 001/002、004–022，再连续执行 023 两次；schema contract 五项通过，经 `huahai_admin_login` 完成 TEST_ONLY 写入与幂等重放，VIEWER 读取成功但写入被拒，login 直读表和 runtime 写表均被拒。临时容器已删除。本地 build 仍报告主 JS 超过 500 kB 的既有体积提示。

## 行为与隔离

- 统一调用可安装的确定性模型，保留水产与种植各自的场景、规则、线索、事件和任务。
- 后台沿用现有“水产预警”入口，按所选基地控制水产或种植回放；读写使用管理会话、CSRF、基地授权、版本 `If-Match` 和幂等键。
- 新版 `/screens/overview` 与 `/screens/base/...` 在“告警与处置”区单独显示 TEST_ONLY 面板。其状态不合并到 `snapshot.alerts`、本站待处置总数、真实遥测、地图风险、短信或设备控制。
- 模拟状态按基地与板块持久化在 `iot.disease_demo_runs`，RLS 按本站授权；数据库登录角色无表直读写，仅可执行受保护 RPC。
- 所有演示状态的 `source_type` 和 `data_truth` 由服务器固定为 `TEST_GENERATOR` / `TEST_ONLY`。病害线索概率保持未校准，不显示感染概率；环境线索不会描述成实验室确诊。
- 功能只有在后台 `HUAI_DISEASE_DEMO_ENABLED=true` 且前端构建 `VITE_DISEASE_DEMO_ENABLED=1` 时显示。数据库迁移 `023_disease_demo_control` 要求精确的 `022_aquaculture_live_configs` 已应用。

## 新增后台 API

所有接口在管理域同源 `/api/iot/admin/v1` 下，由当前 session 和授权基地范围控制：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/disease-demo?station_id={UUID}` | 读取本站两个独立板块的演示状态 |
| POST | `/disease-demo/{station_id}/{sector}/reset` | 选场景、设置随机种子并开始一轮 |
| POST | `/disease-demo/{station_id}/{sector}/advance` | 推进模拟时钟 |
| POST | `/disease-demo/{station_id}/{sector}/ack` | 记录演示事件确认 |
| POST | `/disease-demo/{station_id}/{sector}/complete-task` | 记录演示巡检任务完成 |

写请求要求 `PLATFORM_SUPER_ADMIN` 或 `ORG_ADMIN`、CSRF、`If-Match` 版本及 `Idempotency-Key`。网站入口 ECS 的 admin method/path map 和 IoT 私网 relay map 都需要精确加入上表的 GET/POST 路径；现有 admin 反向代理位置可复用，但上线前须读取并哈希比对线上 map。vhost 不应因此扩大通用代理范围。

当前本地 Nginx 模板 [`deploy/nginx-admin-route-map.conf.example`](../deploy/nginx-admin-route-map.conf.example) SHA256 为 `bf46f5b2e4c9e4c150293613c57c3c74a5368813bca162451b8ce45ed34c1b15`。模板新增的白名单行是 GET `/api/iot/admin/v1/disease-demo`，以及 UUID 站点路径下 sector 限定为 `(aquaculture|plant)`、action 限定为 `reset|advance|ack|complete-task` 的四条 POST。它是本地参考模板，不是线上 map 的哈希或已发布配置。

## 发布顺序与验收

1. 只读核验当前网站入口 JS/CSS、edge/relay map、IoT 管理服务、数据库 migration ledger；为两个 ECS 和目标数据库生成各自备份，并在隔离库演练 023。
2. 按服务器独立批准的部署动作安装后端候选，应用 023，检查 schema contract、RLS、权限、API 401/403/404 边界；之后启用 `HUAI_DISEASE_DEMO_ENABLED=true` 并重启管理 API。
3. 更新两侧 Nginx method/path map；构建前端时设置 `VITE_DISEASE_DEMO_ENABLED=1`，只用本次生成的资源名和 SHA 建立精确静态包、暂存、预检和原子入口切换。历史 `install_screen_*` 脚本固定旧哈希，不能直接复用。
4. 登录后分别验证平台总屏与一个授权基地屏；切换基地后只读该基地的演示状态。后台切换水产／种植场景并推进一步，大屏在刷新周期内同步更新；真实顶部待处置数、`snapshot.alerts`、遥测和地图数据保持不变。
5. 回滚时先关闭 `HUAI_DISEASE_DEMO_ENABLED` 并回退前端静态入口；保留 023 表、审计和 TEST_ONLY 历史，不删除真实告警或历史迁移。Nginx 如需回退，按原 route-map 哈希恢复。

迁移文件 [`023_disease_demo_control.sql`](../sql/postgresql/migrations/023_disease_demo_control.sql) SHA256 为 `d30be41f4511eb59affb3eb51f246fca02525a0fcfd17fac72dae8b431b89b75`。本地生产模式构建用 `VITE_DISEASE_DEMO_ENABLED=1`：入口 HTML SHA256 `37452a12371b3d07f69c5dd6b1d9fd1c36dcbf80cc82c119120cbadc278c3d02`，主 JS `index-DPfdCax6.js` SHA256 `02ac8cd5edda3873cb2110aaaa6389de8e0fff24917ca363ec16e0dacb555838`，CSS `index-ClYd5SwV.css` SHA256 `9115265fa7a09bc16a834f2a9e91783cc2df0e09b73eb0eb37acf6c362f7cd9b`。这些仅是本地候选构建值；发布包的完整文件清单与压缩包 SHA 应以交付 manifest 为准。

实际执行者须以发布时重新读取的线上值为 CAS 基线。当前候选尚无线上 API、静态资源或数据库状态的发布声明。
