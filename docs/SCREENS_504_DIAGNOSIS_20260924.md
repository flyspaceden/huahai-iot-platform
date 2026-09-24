# 阳江大屏 `ADMIN_HTTP_504`：诊断与修复候选

日期：2026-09-24。此记录把网站、IoT 代理、管理服务、数据库与本地候选分开；**生产修复状态以文末验收记录为准**。

## 已证实的故障路径

用户在阳江固定大屏看到 `基地大屏不可用：ADMIN_HTTP_504`。网站 ECS 的 Nginx 日志显示，阳江 `/screens/{id}/bootstrap` 在 15 秒内未收到 IoT 管理服务响应头；IoT ECS 的私网代理也记录到向本机 `127.0.0.1:8081` 等待响应头超时。静态页面和匿名鉴权拒绝并非这个 504 的来源。2026-09-24 13:00–13:29 中国时间，网站日志中该基地 bootstrap 为 **47 次 200、7 次 504**，本站快照为 **47 次 200**，基地草稿为 **1 次 200、3 次 504**。此结果说明错误具有间歇性，且配置页也受影响；不等于所有 504 都由同一条 SQL 导致。

管理服务保持 active，现场只读检查无重启，系统负载正常。现网数据库登记 **48 个指标定义**，生产 `screens.py` SHA256 为 `f99d861c1b92d3eac8fe8455136703def82b4ce924385841b7a0fa06edb5629a`。该版本在构建 bootstrap、草稿响应时，对每个指标都重新执行 `metrics(station)`；一次调用又分别读取网关和传感器。因此只为筛选可展示指标就会多出约 **96 次受保护数据库读取**。本地候选把指标集合一次算出并复用，不改变返回内容或权限过滤。

另一个独立问题是会话时间戳：IoT 管理服务日志在 13:26、13:29 记录 `session activity timestamps cannot move backwards`，堆栈落在 `touch_session`。生产库中的 `admin_rpc.touch_session` 和 `admin_rpc.rotate_session` 均保留了旧的 `idle_expires_at = least(...)` 写法，而会话表更新触发器 `admin_sessions_update_guard` 仍启用。多个标签页请求乱序时，较早请求可能把已经延长的空闲截止时间写回更早值，被安全触发器拒绝。这个问题解释同会话的间歇 `INTERNAL_ERROR`，也会给并发读取增加干扰；不能仅凭它断定每次 504 的具体等待点。

## 候选与验证

- `src/huahai_iot_admin/screens.py` 只把 bootstrap、草稿读取和草稿保存回包的指标集合计算改成每请求一次；回归测试限制网关／传感器读取次数。生产候选 SHA256 `1c6c898096a47a10755a17e2e7886ec31170be8ce7680d3ef6b4f0ebd05ef3c4`。
- `sql/postgresql/screens/003_session_activity_monotonic.sql` 仅替换两条会话函数，使 `last_seen_at` 和 `idle_expires_at` 保持单调，同时继续受 `absolute_expires_at` 限制；不删除或放宽原安全触发器，不修改角色授权。另有仅用于紧急回退的旧函数定义文件，回退会重新暴露原竞态。
- 本地 41 项会话／短信／大屏相关测试通过；数据库专项目录 15 项通过。真实隔离 PostgreSQL 16.15 演练通过乱序 touch、令牌续期、触发器和权限行为；其余需专用数据库的测试在普通本地运行中按既有条件跳过。Ruff、Python 编译与脚本语法检查通过。
- 发布候选包位于本地忽略的 `outputs/screens/504-fix-20260924/release.tar.gz`，SHA256 `9336254aa42e2009cc94ef8c0dc381ef0b4bf98ef170b60e4499d18b8fdab977`；包含一份 Python 文件、向前／回退 SQL、精确校验安装脚本及 SHA 清单。尚未上传或应用。
- 生产只读核对 `t-gz06y05o3c6da0w` 返回 48 个指标、现行 `screens.py` 的预期 SHA。`t-gz06y06ufo4owsg` 核对到 `touch_session` 的时间倒退异常确实发生在管理服务堆栈、`admin_sessions_update_guard` 仍启用，原会话行数为 70。原两函数 `pg_get_functiondef` MD5 分别为 `66d0ba8174d4a382e19c87aa3ed95dd2` 和 `b990e0a7bda18a926dc66431d6e5aacf`，属主均为 `huahai_admin_rpc_owner`，仍为 `SECURITY DEFINER`。
- 目标 ECS 只读备份任务 `t-gz06y07asbtrh1c` 成功：`/data/backups/huahai-screen-504-preflight-20260924/` 中旧代码 SHA256 `f99d861c1b92d3eac8fe8455136703def82b4ce924385841b7a0fa06edb5629a`，现行函数定义归档 SHA256 `a3cdead006df93da9903fe987464e5e105b40807d7180a3352f4c65d6d15b965`，完整数据库归档 SHA256 `72914dd1f6bed7ab466bebe76d34adb4aa4dcae9854d05b1db089c5c84ecb79c`，`pg_restore -l` 校验通过。备份创建未替换任何函数或运行文件。

## 生产门禁与回退

上线前只在 IoT ECS 留存根目录私有备份，复核当前 Python 文件 SHA、两函数定义 MD5／属主／`SECURITY DEFINER`、触发器与执行权限，并执行安装脚本 `--check`。实际切换顺序为数据库函数事务 → 单文件原子替换 → 管理服务有界重启和 `readyz`／未登录 401 检查；出错时按备份恢复两条旧函数及原 Python 文件。迁移不对会话行、遥测、基地配置或设备程序做历史回填。发布后需用已登录账号复测阳江大屏、配置页和平台总屏，并观察 504 与会话触发器错误是否再现；单次健康检查不能证明长期稳定。
