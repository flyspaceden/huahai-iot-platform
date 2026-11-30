# 保险公司查看授权 第 2–4 期：开发中替用户做的决定（2026-11-29）

第 2、3、4 期一起开发期间，执行者（主控）在没有逐条请示用户的情况下做的全部决定，原文照录自开发台账，按时间顺序。每条格式：决定 — 理由 — 错了的代价。用户看过后如有不同意的，指出编号对应的那条即可返工。

设备离线口径（I-3）已由用户 2026-11-29 确认：**A，只认合格读数**（维持现状，代码不改）。

1. Ruling: 每个任务都用自己的工作目录（计划里写“主工作目录”的 P2T1、P2T5、P2T7 也另开） — 主工作目录要留给主控合并，几个任务在同一目录切分支会互相打断 — 错了的代价：多几个目录，无功能影响。
2. Ruling: 三份计划共用这一本台账 — 排期是三期一起排的，分开记会丢跨期依赖 — 错了的代价：无。
3. Ruling: 提交署名用 Opus 5.5 — 系统提示要求 — 无。
4. Ruling: 模型按仓库 CLAUDE.md：写 Opus medium、审 Opus high、终审 Opus xhigh — 用户规定 — 无。
5. Ruling: nginx 农事示例三处追加的合并冲突在合并时手工合 — 都是追加行 — 错了的代价：合并时多一次手工处理。
6. Ruling: 小程序 config.js 不存在于新工作目录（被 gitignore），从 release 目录复制了一份本地配置 — `npm run check` 和页面测试需要 — 无（不提交）。
7. Ruling: admin-web 的 node_modules 用指向主工作目录的软链 — 第 1 期同做法 — 无。
8. Ruling: 小程序 `npm run check` 在基线 0a99192 就失败（pages/reports/index.wxml missing handler reload），不是本期引入，本期不修；小程序任务的验收以“除这一条外通过”为准 — 修它属于别的会话的报表页 — 错了的代价：上传前仍需有人修这条。
9. Ruling: P2T9 登录分流只加在微信会话分支，平台管理员（IAM_COOKIE）不分流 — 平台超管不可能同时是保险人员（手机号互斥、后台账号是平台账号） — 错了的代价：无。
10. Ruling（P3T4 疑虑 1）: 首页接口 Home 的每口塘加 `offline: bool|null`（已改 shared-context-p2.md 和第 2 期计划），P2T7 实现；P3T4 在修复轮改用它算“设备在线数” — status 只能表达一种状态，大屏在线数会偏高 — 错了的代价：多一个字段。
11. Ruling（P3T4 疑虑 3）: 预览页顶栏用“关闭预览”而不是“退出” — 预览者是平台超管，退出会登出后台 — 无。
12. Ruling（P3T4 疑虑 4）: 文件下载地址带 as_insurer 无害，P3T2 以凭据里记的 as_insurer 为准 — 无。
13. Ruling（P4T1 疑虑 1）: 三个旧回退往返用例（alerts_v2_schema rollback、insurers_070 round trip、insurer_read_072 round trip）在 076 常驻后要先回退 076 —— 交给 P4T6 合并时修 — 那三个文件不在 P4T1 范围 — 错了的代价：P4T6 前这三条在常驻 076 的库上失败。
14. Ruling（P4T1 疑虑 2、3、4）: 接受实现者的解读（写函数返回 my_channels 形状且 NULL 表示不限；订阅额度按字面；发送记录多记 credit_grant_id/credit_template_id）— 都不违反接口 — P4T3 调用时以实际签名为准。
15. Ruling（P4T1 疑虑 5）: reserve 后崩溃停在 SENDING 的行：insurer_alert_due 把超过 30 分钟的 SENDING 改成 FAILED、reason_code=UNKNOWN_RESULT，且不再重试（宁可漏发也不重复发；30 分钟同现有 BUSY_GIVE_UP）— 在审查修复轮做 — 错了的代价：极少数提醒漏发。
16. Ruling（P2T10 疑虑 2、3）: 类型标签用中性色（muted），在修复轮或合并时顺手改；页头副标题只写“只读”不显示姓名 — 首页只读 /home — 无。
17. Ruling（P3T4 ⚠️ 1，确认为真缺口）: P3T3 的“保险电脑账号只放行”清单必须包含 `POST /auth/session/bootstrap` 和 `POST /auth/refresh`（以及登录、退出、/me、/me/logins），否则刷新页面、续期、换文件凭据前的 bootstrap 都会失败 — 派 P3T3 时写进主控补充 — 错了的代价：保险大屏刷新即掉线。
18. Ruling（P2T13）: 已结束预警的数值标签用“最后数值”而非“当前值”、单塘预警页标题带塘名（塘详情跳转时带 unit_name 参数）——两条都是文案细节，记为 minor，合并时或修复轮顺手改 — 无。
19. Ruling（P2T1 疑虑 1、2、3）: 接受改 test_insurers_070_postgres.py 的 LATER_DOWNS（加 074 回退）；接受三个内部辅助函数（属主 huahai_owner、只授 huahai_admin_rpc_owner）；停用只作废影子账号的电脑会话（同 018）— 都是为满足需求的必要手段 — 无。
20. Ruling（P2T1 疑虑 5）: widen 也要用“去掉失效的”口径：被看的那口塘本身必须仍可读（否则 404），范围里其他失效的单元去掉继续 — 否则一口别的塘刚收回就让记录/资料整页 404（Review Focus 5 的同类问题）；去掉只会缩小资料可见集合 S，偏安全 — 修复轮做 — 错了的代价：无。
21. Ruling（P4T1 ⚠️ 未配置通道）: P4T2 在通道没配置时不调 reserve，直接 finish(..., 'FAILED', 'NOT_CONFIGURED')；否则会被 reserve 永久记成 NOT_BOUND/NO_CREDIT — 派 P4T2 时写进主控补充 — 无。
22. Ruling（P4T1 ⚠️ 解除微信绑定是否删服务号绑定）: 删。平台“解除微信绑定”通常是换了微信，旧微信的服务号不应继续收提醒。074 时 insurer_channel_bindings 还不存在，所以由 P4T6 合并时在 076 里 CREATE OR REPLACE admin_rpc.insurer_member_unbind_wechat（074 原文 + 删除这个人的 insurer_channel_bindings 行），回退恢复 074 版 — 错了的代价：保险人员换微信后需要重新绑服务号（本来也要）。
23. Ruling（P2T13 Minor 1）: 把 `/alerts` 加进 shared.js 的 IDENTITY_PATHS（跨公司预警接口对保险人员恒为 200，404 只意味着已不是保险人员）— 在 P2T14 合并小程序时改 — 错了的代价：无。
24. Ruling（P2T11 疑虑）: ①塘详情里的预警状态文字和预警页（P2T13 view.js）一致，只用“进行中 / 养殖方处理中 / 已恢复 / 已结束”四种，不用 alerts.js 的 stateText；②地块那一行写“作物”，塘口写“品种”（样稿）；③档案 status 是单元状态，按现做法只认 ALERTING/OFFLINE、其余不显示即可；④预报全部列出可接受；⑤当前塘期取 OPEN 那一期 — ①②进修复轮或 Task 12 顺手改 — 无。
25. Ruling（P2T1 Minor 2）: 接受 x-farm-expected-actor 不一致时返回 403 — 这是第 1 期就有的“切换账号保护”，不是授权判断，不泄露任何塘是否存在 — 无。
26. Ruling（P2T1 ⚠️ 保险公司整家停用不作废会话）: 不补 — 停用后 current_insurer 为空，所有 /insurer 读取即刻 404、小程序据 /me 退回登录页，已满足“看不到” — 错了的代价：停用的保险公司的人仍持有无用的会话直到过期。
27. Ruling（tx.insurer_visible 可能过时）: P2T5 判断转塘对方塘名能否显示时，以 tx.insurer_units（已在本事务内去掉失效的）为准，不用 tx.insurer_visible — 派 P2T5 时写明 — 无。
28. Ruling: 预警四种状态的映射在 unit/view.js 和 alerts/view.js 各一份，P2T14 合并小程序时统一成一份（放进 insurer/shared.js） — 两任务并行时不能共改 shared.js — 无。
29. Ruling（P2T5 疑虑）: ①没授权的对方塘不论几口都合成一项“其他塘”，不透露数量 — 偏安全 — 无；②daily 的 direction 沿用 service.daily 原值 — 接口只约束 events — 无；③cycles 不排除作废放苗留下的塘期，审查若认为应排除再改 — 无。
30. Ruling（P2T3 疑虑 1–4）: 接受：跨公司每家每种状态取 200 条、超出时 more 为真；单塘 open 合并后按 opened_at 新的在前、ended 沿用原排序；alert_id 格式不对先 422（不泄露任何塘信息）；白名单测试查小写 claimed（大写的 CLAIMED 是接口规定的 handling 取值）— 都不违反接口 — 无。
31. Ruling（P2T6 疑虑）: ①接受 authorize(ctx, request, unit_id, asset_id) 的签名 — 计划要求只经 ctx 开事务 — P3T2 加 as_insurer 时按此签名；②报告多要求最新版本的 v.unit_ids 也全在 S 里，保留（更严）；③报告一支没有 HTTP 用例，审查判断是否需要补；④下载时会话核对靠每次请求重新认证 + 凭据里的会话一致，接受；⑤E501 不管。
32. Ruling（P4T2 疑虑 1，推翻先前“直接 finish NOT_CONFIGURED”的裁定）: 采用 (b)——在 P4T2 分支里改 076 的 insurer_alert_reserve：本行通道对应的 appid（或小程序的 template_id）参数为 NULL 时，把行置 SKIPPED、reason_code='NOT_CONFIGURED'（不扣额度）；dispatch 去掉“有一个通道没配置就整体返回 0”，照常 reserve — 先前裁定在 076 的接口下做不到；只配一个通道时另一个通道的行被跳过，已配置的照常发 — 修复轮做 — 错了的代价：平台以后补配通道，之前跳过的提醒不补发。
33. Ruling（P4T2 疑虑 3）: 发送结果不明也照常重试最多 3 次，接受 — 与养殖公司现有通知行为一致；服务号有 client_msg_id 去重 — 错了的代价：小程序订阅消息偶尔重复一次。
34. Ruling（P4T2 疑虑 4）: 部署时 076 必须先于代码执行，写进 P4T6 的部署说明。
35. Ruling（P3T1 疑虑 1）: test_insurers_070_postgres.py 的 LATER_DOWNS 补 075（以及 076）的回退行，交给合并任务（P3T6 加 075、P4T6 加 076），与 P4T1 转交的三个往返用例一起处理 — 无。
36. Ruling（P3T1 疑虑 2）: 接受：预览已停用的保险公司 404；ensure_insurer_shadow_account 对已关联的电脑账号照 015 口径、不动旧的公司范围行；insurer_screen_identity 只靠只授 huahai_admin_login — 无。
37. Ruling（P3T1 疑虑 3）: 保险人员要先在小程序验证手机号（认领时短信验证）才能扫码，符合计划 — 无。
38. Ruling（P2T12 疑虑 1–6）: 接受：非 PDF/图片的资料提示“暂不能在手机上打开”；previewImage 关掉长按菜单（不做保存，符合设计稿）；缩略图下载失败只在格子里重试（换凭据的 401 仍由 api.js 统一回登录）；报告日期写“起 至 止”；缩略图下原文件；测试期望里加 /photos（照片对所有类型都有）— 无。
39. Ruling（P2T2 疑虑 1）: 允许 P2T2 把 tests/farm/test_insurer_access_postgres.py:40-41 的档案字段更新为加上 status、species、geometry 的新集合 — 那是第 1 期按旧接口写的断言，接口按计划变了 — 修复轮做 — 无。
40. Ruling（P2T2 疑虑 2）: 盒子没起名时不回落成盒子编码，按出现顺序叫“盒子1”“盒子2”，接受 — 白名单不给采集配置 — 无。
41. Ruling（P2T2 疑虑 3）: 读数只收设备来源、质量合格的读数（同 alert_cases._series 口径），接受 — 无。
42. Ruling（P2T6 Minor 1）: 报告分支的正向用例（直接插 quality_reports/versions/media_assets，验证只挂本塘的能列能下、挂两塘且另一塘没开 DOCUMENTS 时不出现）交给 P2T14 补 — 无。
43. Ruling（P2T6 Minor 2）: 保险凭据加 `"kind":"INSURER"` 并在下载时核对，由 P3T2 改凭据（加 as_insurer）时一并做 — 加固，免得以后结构变化导致两种凭据通用 — 无。
44. Ruling（偏离计划“同一事务”）: 保险排队放进保存点，出错回滚保存点、记日志、继续 — 计划要求同一事务会让保险部分的任何错误阻断养殖公司提醒，现有功能优先（设计稿：现有养殖公司提醒行为不变）— 错了的代价：保险排队失败时这条预警的保险提醒丢失（有日志）。
45. Ruling: notify_once 里保险 dispatch try/except 只记日志；发送成功后回写失败再重试 — 同理 — 无。
46. Ruling（P3T1 Important 2，规格缺口）: 075 回退在删表前停用全部登记的保险电脑账号并作废会话 — 否则回退后它们能凭短信登录拿到后台只读 — 错了的代价：回退后保险人员要等重新执行 075 才能再登录大屏。
47. P2T4 写完（2a6b45d），审查中。Ruling（P2T4 疑虑 1）: 多写的“外呼时收回授权→404”用例保留 — 正是计划要求的行为 — 无。
48. Ruling（P2T7 疑虑 1、2、4、5）: 接受 stats.offline=2 的用例改动（为验证 offline 口径多加了一口塘）；读数函数用替身补造读数；DEVICES 事务返回 ISO 字符串后在事务外解析；某家公司 operation 出非 404 错误时整页 500 不吞（编程错误应暴露，小程序首页会显示可重试的读取失败，不会退回登录）— 无。疑虑 3（首页读数不按来源和质量过滤）交审查判断是否要与读数接口同口径。
49. Ruling: 首页读数、离线判断都跟单塘读数接口同口径（来源为空或 DEVICE、质量为空或 GOOD、有限数字；value_text 用 _num 规范化）— 保险公司首页和详情必须一致，不合格读数（如探头脱水读成 0）不能给保险公司看 — 偏离计划“离线和养殖公司设备页一致”（device_board 不看质量）— 错了的代价：保险首页的离线判断可能比养殖公司设备页更“严”。
50. Ruling: 判断函数在 P2T14 合并时抽成一份，insurer_home 与 insurer_monitor 共用。
51. Ruling（P4T4 疑虑）: ①服务号“已绑定但没关注”也给“解除绑定”按钮（方便换绑）— 修复轮或合并时改一行；②养殖公司的人已登录时点开 insurer=1 的链接落到“我的公司”列表，可接受；③首次登录途中去验证手机号会丢 insurer_next、最后进保险首页，可接受（现有 alert_company 同样会丢），记 minor；④PATCH/DELETE 先在 me 页本地补，P2T14 合并时挪进 shared.js 的 api — 无。
52. Ruling: P2T14 提前开始（不等第 3、4 期）— 它只合并第 2 期分支；第 3、4 期分支都基于 p2-base，之后由 P3T6、P4T6 在其上合并并解决冲突 — 错了的代价：P3T6/P4T6 多处理几处合并冲突（nginx 示例、Ctx）。
53. Ruling（P3T2 疑虑 1）: 第 1 期在 api.py 的 /insurer/me、/insurer/units 也要认 as_insurer（非平台超管带参数 404、平台超管按预览返回）— 交 P3T6 合并时改（api.py 不在 P3T2 清单）— 错了的代价：非平台的人带参数拿到的只是自己的数据，无越权。
54. Ruling（P3T2 疑虑 3）: 下载先核会话再解凭据，多一次查询，接受 — 保证会话失效先 401 — 无。
55. Ruling（P3T3 疑虑 1）: 保险电脑账号走短信登录停在 ONBOARDING_REQUIRED、不签发会话，保持现状 — 设计稿规定保险人员只扫码登录大屏，不提供其他电脑登录方式，更严 — 错了的代价：无（扫码是唯一入口）。疑虑 2、3 接受。
56. Ruling（P4T3 疑虑 1）: DELETE /insurer/me/alert-channels/wechat-oa 的 nginx 放行从主表 nginx-farm-route-map.conf.example 挪到 deploy/nginx/farm-oa-binding-routes.conf（养殖公司服务号的 DELETE 就放在那里，主表测试禁止 DELETE）— 修复轮做 — 无。
57. Ruling（P4T3 疑虑 2、3、4）: 查不到关注状态按“已关注”记；订阅接口没配置 503、模板对不上 422（照养殖公司接口）；bind-token 只返回 {url} — 接受 — 无。
58. Ruling（推翻先前“DELETE 挪到 oa-binding conf、其余留主表”）: 照养殖公司惯例——GET alert-channels、POST alert-subscriptions 进 farm-alerts-v2-routes.conf；bind-token、DELETE 进 farm-oa-binding-routes.conf；4 条从主表删；PATCH /insurer/me 留主表 — 无。
59. Ruling: 保险这一路的 NO_COMPANY、TAKEN 结果页换成保险人员适用的文案 — 无。
60. Ruling（P3T3 ⚠️ 2）: 保险在用人员拿不到保险电脑账号时扫码直接拒绝，不回落到旧的有公司范围的后台账号 — 否则保险人员可凭旧账号进完整后台，违反“只能进保险大屏” — 错了的代价：极少数既是保险人员又有旧后台账号的人不能扫码登录（需平台处理旧账号）。
61. Ruling（P3T3 修复轮 1 卡点）: 授权 P3T3 在本分支改 075：qr_login_poll 的 CONFIRMED 结果多返回 insurer=farm.person_is_active_insurer(扫码人)；account_for 遇 insurer 为真却拿不到保险电脑账号时拒绝 — 后台身份无权直接调该函数，poll 是唯一现成通道 — 错了的代价：075 返回约定多一个键（向后兼容）。
62. Ruling: 接受改 test_alert_nginx_routes.py；预警状态换算放在 insurer/alert-state.js 由 shared.js 导出；平台基线以 cea5c7a 重建的 137 条为准。
63. Ruling（偏离排期）: 第 2 期的本机验收（Step 4）不单独做，等 P3T6、P4T6 合并完后，一个验收子代理一次验收三期（三份验收清单合起来）— 节省重复搭场景，验收对象是最终合并后的代码 — 错了的代价：第 2 期问题晚发现一点。
64. Ruling（I-3）: 设备离线口径暂维持“只认合格读数”（方案 A），在最终消息里请用户在 A/B 之间拍板 — 这是业务口径，按用户要求不自己定 — 错了的代价：改 B 需要再改首页和单塘设备两处。
65. Ruling（最终审查 Declined：设计稿 §7“保险公司停用后立即不能登录”）: 维持“能登录但什么都看不到、/me 退回登录页”— 与 P2T1 时的裁定一致，效果上看不到任何数据 — 错了的代价：如需字面“不能登录”，要在停用保险公司时作废其全部会话（074 加几行）。
66. Ruling（验收待定项）: 平台“解除微信绑定”时一并作废这个人的保险电脑会话 — 解绑通常是换了微信，扫码得来的电脑会话也应失效 — 错了的代价：保险人员解绑后需要重新扫码登录大屏。

**用户确认（2026-11-29）**：设备离线口径选 A——保险公司看到的离线、首页读数、单塘设备都只认来源为设备、质量合格的读数；与养殖公司设备页口径不同是有意的。

## 第 5 期（保险大屏幕账号，迁移 077）裁定

1. “一直登录”实现为空闲和最长时长都 10 年；重设密码、停用大屏幕账号、停用保险公司、077 回退时退出。要真正无期限需改会话表约束。
2. 大屏幕账号续期不换令牌、只延长时间——否则续期响应丢失（断网 / 休眠）会被判旧令牌重用、整会话作废，需要人到现场输密码。代价：令牌长期不变，可用重设密码 / 停用收回。
3. 改名只改登记表、不碰电脑账号（撤回过一次“同步显示名”，因它会让电脑账号版本号变化、挂墙屏幕掉线）。代价：后台“我是谁”显示建号时的名字，纯外观。
4. 通用账号管理对已登记为保险电脑账号 / 大屏幕账号的电脑账号拒绝改状态、密码、角色、范围（含“收回角色 / 换范围”申请单），提示到“保险公司”页管理，列表照常显示。
5. 075、074 回退在 iam.insurer_display_accounts 还在时拒绝执行；075 正向在 077 已存在时拒绝执行。
6. 保险公司停用时，“大屏幕账号”标签顶部提示“保险公司已停用，这些大屏幕账号现在都不能登录”，每行写“暂不能登录”；恢复不二次确认，停用要。
7. 大屏标题过长时公司、基地各截到 1 字仍放不下就从前往后整段去掉，塘名优先保留。
8. 执行 077 的人须是超级用户或两个函数属主角色的成员（部署说明 §16.9 有核对语句）。

范围外记录（未改）：第 3 期遗留——复用影子账号 / 019 手机邀请单理论上能指向 075 的保险电脑账号（大屏幕账号无手机号不受影响）；077 之后单独重跑 009/027/029/030/001/128/129 会覆盖包装层。
