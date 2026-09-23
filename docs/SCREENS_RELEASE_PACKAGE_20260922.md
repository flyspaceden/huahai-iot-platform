# 独立基地大屏与手机号短信：本地审查包

日期：2026-09-22（美东），2026-09-23 补充旧静态别名。此压缩包的清单仍标记 `deployable=false`，表示它不是可直接执行的安装器；其经 SHA 核对的 Nginx 候选后来在独立备份、迁移演练和实机语法检查后手动用于公网切换。最终行为见[试点发布记录](SCREENS_PILOT_RELEASE_20260923.md)。包内没有密码、AccessKey、HMAC secret、证书或服务器环境文件。

## 本地交付

- [当前候选压缩包](../outputs/screen-release-review-20260923-alias-closed/candidate-review.tar.gz)，SHA256 `edc77c93d7e4b3907db633431ba1b63386bcc36aad8bfc1e203b5252238b1286`。
- [当前审核清单](../outputs/screen-release-review-20260923-alias-closed/manifest.json)与[压缩包摘要](../outputs/screen-release-review-20260923-alias-closed/archive.sha256)。清单列 26 个文件及各自 SHA256，包含线上原文件的预期摘要、三份新迁移顺序；模板状态仍注明 2026-09-23 01:16 UTC 的控制台复核时间，未伪称之后再次核验。
- [前一版审核包](../outputs/screen-release-review-20260923-approved/candidate-review.tar.gz) SHA256 `298bde512b84b2d6525099210295b843dda9276f91babb01b6a00fcf85c610c4`，其运行源码和前端资产与当前包逐字节相同，已用于第一阶段运行层安装；但该版**未封闭 `/screen-api/` 与 webroot 中的旧静态备份目录，不能用于公网切换**。
- [首次提交时的历史审核包](../outputs/screen-release-review-20260922/candidate-review.tar.gz)仍保留，原摘要 `48456856d978ff30f278e0d22dc60ba627a37c96fd6bec1de1f35812242b0b27`。它的清单记录当时的 `PENDING`，不再代表最新模板状态。
- 可复现构建器：[build_screen_release_candidate.py](../scripts/build_screen_release_candidate.py)。它只读取本地已保存的线上配置快照和候选代码，验证快照 SHA，任何一项变化即拒绝生成；不连接云服务器。

包内 14 个运行源码为已合并大屏/短信功能相对当前线上需新增或替换的文件；3 个 SQL 为 `screens/000`、`screens/001`、`phone_auth/001`；5 个文件是 API 模式前端入口与资产；4 个 `review/` Nginx 配置是分别以网站/Iot 当前实际原文为底生成的**审查用替换候选**。其余 90 个本次已核对与线上逐字节相同的运行源码、水产/说明书既有模块、以及旧静态资产不会随本包覆盖。

## 路由候选的确切变化

- 网站管理全局配置和 IoT 管理路由各以线上现有 151 条白名单为底，得到 175 条；保留原水产与说明书路由及网站的严格 UUID 匹配，新增 24 条屏幕/短信入口。
- 网站公开 IoT API 保留 `/api/iot/v1/metrics`、既有测试入口拒绝规则和未知 API 拒绝规则；把旧基地目录、站点读数/历史/检测/建议、旧大屏总览与 WebSocket 的四个 location 改为 404。既有受管理权限控制的内部业务路径在公开 Nginx 本就没有开通。
- 网站旧 `/screen/`、`/screen-v2/` 和旧共享密码页的审查候选改为跳转至管理域 `/screens`。无 Cookie 实测 `/screen-api/` 仍返回旧大屏 HTML，且 webroot 内有 `screen.old`、`screen.before-*` 与点号开头的历史备份目录；当前候选新增精确范围正则，对这些旧静态别名返回 404。测试用无网络 Nginx 容器验证 7 个别名 404、5 个旧入口 302、普通页面 200，`nginx -t` 通过。实际发布前仍须在目标机核对 include 顺序和返回头。
- 包内两个 Nginx 角色配置已分别在本地不联网的 Nginx 容器通过 `nginx -t`。网站模拟配置补了线上已存在的 `huahai_public_iot_rest` 限流区声明；这不是两台真实服务器的 `nginx -t` 结果。

## 启用门禁

阿里云专用模板 `SMS_512630113` 经[控制台复核](ALIYUN_SMS_TEMPLATE_20260922.md)为**通过、正常**。华海签名“可用-异常”的资质提示已由用户知悉，并明确不作为本次继续推进的阻断项。控制台与应用经受限私网转发的单条测试都获用户收件确认。专用最小权限 RAM 身份与私有配置已完成，见[发布准备记录](SCREENS_RELEASE_PREPARATION_20260923.md)；公网新路由后来已切换，状态见[试点发布记录](SCREENS_PILOT_RELEASE_20260923.md)。本包不包含凭据。阿里云验证码防盗刷监控仍未开启，账号共用其他业务，未擅自改变全局额度或安全阈值。

两台服务器原文件 SHA、程序/数据库/Nginx/静态资源备份及生产数据隔离恢复演练见[发布准备记录](SCREENS_RELEASE_PREPARATION_20260923.md)。当时列出的应用短信收件、两层路由实机 `nginx -t`、旧应用层匿名接口关闭及全新浏览器会话权限检查，后续均按[试点发布记录](SCREENS_PILOT_RELEASE_20260923.md)执行。回滚程序时保留更严格的范围限制和新审计记录，不重新开放旧全局 API；真实盒子数据及电视显示另行验收。

## 已确定的单基地试点范围

用户选择 `yangjiang_field_01`（阳江设备联调点）作为首个基地；甲/乙公司权限先用隔离测试账号验收，不向真实客户开放测试身份。线上现有有效角色仅有 1 个平台超管，尚无公司管理员；测试账号应在隔离环境中使用不同公司范围验证，且不能把平台身份当作公司身份。测试通过后再明确真实公司管理员的开通对象与手机号码。试点公网切换仍取决于应用短信真实发送、旧匿名数据 API 同窗口关闭及全新会话的权限验证。
