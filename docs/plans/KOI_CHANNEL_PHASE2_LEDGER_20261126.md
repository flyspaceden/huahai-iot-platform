# 锦鲤通道第 2 步执行台账 — 计划：docs/plans/KOI_CHANNEL_PHASE2_PLAN_20261126.md

Spec: docs/plans/KOI_CHANNEL_DESIGN_20261125.md §9, §11 步骤 2（可读）。
用户指定执行方式：写代码 opus effort=medium；任务审查 opus effort=high；最终审查 opus effort=xhigh；不冲突的任务可并行（用户明示，覆盖技能“实现者不得并行”的默认）。
起点：后端 claude/koi-channel @ bea325e；小程序 claude/mini-koi @ e7d6230（工作区 project.config.json 有开发者工具改写的未提交改动，config.js / project.private.config.json 为本机预览，均不提交）。
用户 2026-11-26 确认计划，R4 改为“要能删除”（已写入计划 bea325e：软删除、photos.void 才能删、编号确认、照片文件保留）。其余 R1–R10 用户认可。

## Pre-flight scan

| 任务对 / 任务 | 共享文件或接口 | 检查结果 |
|---|---|---|
| T1 → T2/T3/T4 | 四张表、`koi.fish.manage`、列授权 | 表节已含 deleted_at/deleted_by 与部分唯一索引，T1 授权列表含二者；一致 |
| T2 ↔ T3 ↔ T4 | api.py、models.py、koi_fish.py、nginx 清单、路由总数 | 计数 251→256→261→264 首尾相接；三者改同文件 → 必须串行 T2→T3→T4 |
| T2 → T3/T4 | `visible_fish`、`fish_row` | T3 写明 visible_fish/列表加 deleted_at IS NULL；T2 定义时就应排除已删除（见 Ruling 1） |
| T3 → T8 | detail.can_delete、deletion 接口 | 接口表 #4 已含 can_delete；T8 第 7 点消费；一致 |
| T4 → T10 | 接口 #10 请求体 `client_command_id + attachments` | 与 queue.js:116/178 行为核对一致；上传 purpose=DOCUMENT 写在 T4 测试 |
| T4 ↔ T5 | 无共享文件 | 可并行 |
| T6 | DEPLOYMENT.md | 依赖 T4 完成（路由与表都定型） |
| T7 → T8/T9/T10 | app.json 分包登记、services/koi-fish.js | T7 先建占位，8/9/10 只改各自目录（T10 另改 pages/sync）→ 8/9/10 可并行 |
| T2 ↔ T7 | 接口形状 | 两仓库不同文件，可并行，以计划接口表为准 |
| T1 自洽 | 迁移 + 测试 | 测试覆盖 RLS/授权/唯一/CHECK/重跑；回退在有数据时拒绝；一致 |
| T2 自洽 | test_duplicate_code（大小写算重复）↔ 部分唯一索引 lower(code) | 一致 |
| T3 自洽 | delete 测试 ↔ R4 | 一致 |
| T4 自洽 | 坏图无小图 ↔ make_thumbnail 返回 None | 一致 |
| T5 自洽 | 状态词要求用现有词 | 由实现者读现有词决定；一致 |
| T8/T9/T10 自洽 | 各自测试与页面描述 | 一致 |

Ruling 1: T2 实现 `visible_fish` / `listing` / `options` 时就排除 `deleted_at IS NOT NULL`（表在 T1 已有该列），T3 只加删除接口 — 免得 T3 回头改 T2 的查询 — 若错：无代价。
Ruling 2: Pillow 不在 pyproject 直接依赖里（经 uv.lock 传递引入，本机 13.0.0；现有塘图校验已依赖它），本步不改依赖声明，`make_thumbnail` 缺 Pillow 返回 None 已兜底 — 若错：生产缺 Pillow 时只是没有小图。
Ruling 3: 并行安排：后端 T2→T3→T4 串行；T5 与 T2–T4 并行；小程序 T7 与后端 T1/T2 并行；T8/T9/T10 并行 — 用户明示允许不冲突并行。

## Progress
- 公共约定抽到 common.md（计划“仓库与基线”到“数据与接口总表”结尾），每个实现者都读它 + 自己的 task-N-brief.md。
- Task 1 dispatched: BASE bea325e（后端），implementer agent a457d8f13a28b196c，opus medium。
- Task 7 dispatched: BASE e7d6230（小程序），implementer agent ab267e76ea96d30ff，opus medium（与 T1 并行，不同仓库）。
- Ruling 4: T5 不与 T2–T4 并行（同一后端工作目录并行提交会把对方已暂存的文件带进自己的提交），改为后端串行 T1→T2→T3→T4→T5→T6 — 若错：只是慢一点。
- Task 7 implementer DONE: f892ada（koi 72/72；全量 61 旧失败同名）。审查派出 agent a4b250076c099c2d0（opus high）。审查说明存 reviewer-instructions.md 复用。
- Ruling 5: 小程序 T8/T9/T10 若要并行，必须各自开独立 git worktree（同一工作目录并行提交会互相带入暂存文件），完成后在 claude/mini-koi 上本地合并 — 若错：合并冲突需手解（三者文件不重叠，概率低）。
- Task 7 review (f892ada): spec ✅，Needs fixes — Important: 小图每次显示全清空重下+逐张整表 setData。修复轮 1 已发回原实现者（连带 minor：noFish 布尔、gallery 去掉 typeof isKoi 防御并补旧测试假 f）。
- Task 7: minor (deferred): gallery setTitle 与 home 重复一行，可并入 farm.js。
- Task 7: minor (deferred): 锦鲤首次打开“我的鱼”tab 时可能闪一下水产照片页骨架（isKoi 初始 false）——交付时开发者工具目测。
- Task 7: minor (deferred): 测试未覆盖 pageLifetimes.hide 丢弃进行中读取、读取中再 reload。
- 交付时问用户：鱼列表“有鱼但筛选/搜索无结果”显示“没有符合条件的鱼”（实现者自定文案）。
- Task 7: fix round 1/5 (1 addressed + 2 minor addressed, 0 open; commits f892ada..a492c7e)
- Task 7: complete (commits e7d6230..a492c7e, review clean)
- Task 7: minor (deferred → 带进 Task 10): tests/photos.test.js:45 假 f 缺 isKoi（被旧失败遮住）。
- Tasks 8/9/10 dispatched 并行，各自 worktree（基于 a492c7e）：t8 → ../huahai-iot-miniapp-koi-t8 分支 claude/mini-koi-t8（agent a049d575e2db953b4）；t9 → …-t9（agent aa6495fc959c3d7d1）；t10 → …-t10（agent a2e1ad13e59aa19dc）。完成后逐个审查，再本地合并进 claude/mini-koi。
- Task 1 implementer DONE_WITH_CONCERNS: c5f579e（72 条相关测试过；另 10 条旧失败：test_effective_permissions 写死端口 55811 ×9、040 断言无锦鲤公司 ×1）。_history_contract_ok 前后均 f。回退演练通过。
- Task 1 concerns 处理：placing 是 SQL 保留字（建表用 "placing"）→ 带进 Task 3 派发；variety 无 DB CHECK、靠后端校验 → 接受；编号入库前须 trim → Task 2 派发提醒；改了 test_effective_permissions.py:216 改用 KOI_ONLY_FARM_CODES → 交审查判断。
- Task 1: complete (commits bea325e..c5f579e, review clean)
- Task 1: minor (deferred): 回退脚本数据检查与 DROP 之间未 LOCK TABLE（停服手工回退风险低）。
- Task 1: minor (deferred): 重跑 044 的 REVOKE ALL 会收回后续迁移补的授权。
- Task 1: minor (deferred): test_effective_permissions.py:216 改动（减 KOI_ONLY_FARM_CODES）本机因写死端口 55811 未能实跑，最终验收在正确端口环境跑一次。
- Task 1: minor (deferred): 044 编号 CHECK code=btrim(code) 只去半角空格 → Task 2 业务层用 Python str.strip() 后再写（全角/制表符也去掉），已写进 T2 派发。
- Task 2 dispatched: BASE c5f579e，implementer agent ac6ad1776ad5c1c58，opus medium。
- Task 10 implementer DONE: e33a4bf（claude/mini-koi-t10；koi 80/80；全量 61 旧失败同名）。concerns：测试里复制了一份 farm() 夹具；相册时间按手机时区；同步页鱼照片沿用业务记录图标。
- Task 9 implementer DONE: 2e63975（claude/mini-koi-t9；新测 12/12、koi 85/85；全量 61 旧失败同名）。concerns：年份含今年共 30 项+“不填”；状态未改不发请求；参赛页不先判权限；非购入时 breeder 置 null；TDD 为事后回退占位验证。
- Task 8 implementer DONE: bbdf827（claude/mini-koi-t8；koi 82/82；全量 61 旧失败同名）。concerns：删除拆成说明弹窗+输入编号弹窗；补体长清空时原有值发 null；换池 command_id 复用规则；…触控区 32px 需目测。
- Task 9: complete (commits a492c7e..2e63975 on claude/mini-koi-t9, review clean)
- Task 9: minor (deferred，最终修复波建议修): 三个表单成功后 finally 复位 saving，跳转前再点会用新 command_id 再写一条（参赛记录/改状态可能重复）。
- Task 9: minor (deferred): 改状态页确认框可连弹两次；版本冲突重读期间表单未锁；参赛页无权限提示；测试缺“已死亡确定后发请求”“参赛重试复用 id”“卸载后丢弃”；编号长度按 UTF-16。
- Task 9: 待确认: 详情页跳 edit/status/show 的参数名须为 fish_id（Task 8 审查核对）；年份 30 项含今年；来源非购入清空生产者——交付时告知用户。
- Task 10 review (e33a4bf): spec ❌ — Critical: onHide 递增 sequence 导致真机拍照/选相册结果被丢弃。修复轮 1 已发回原实现者（连带 minor：size 缺失文案、navigateBack fail、两种提示文案与整 body 测试）。
- Task 10: minor (deferred): record-time 组件自带“实际发生时间”标题与页面“拍摄时间”叫法重复（组件不改）。
- 带给后端 Task 4 的核对点：接口 10 接受 purpose=DOCUMENT 的素材、length_cm:null、带 +08:00 的 taken_at；/sync/receipts 回执须为非空对象；鱼不在养/已删除返回 409/404。
- Task 8 review (bbdf827): spec ✅，Needs fixes — Important: preview 的 opening 只在 active 时复位会永久卡死；queue.list 抛错整页空白。修复轮 1 已发回原实现者（连带 minor：不在养换池测试、写死颜色、体长清空提示、删除弹窗文案）。
- Task 8: minor (deferred): 晚到结果只测了卸载未测换账号；每次看原图后整页重读（与 gallery/detail 一致）。
- Task 10: fix round 1/5 (1 critical + 4 minor addressed, 0 open; commits e33a4bf..e395064)
- Task 10: complete (commits a492c7e..e395064 on claude/mini-koi-t10, review clean)
- Task 10: minor (deferred): 换账号期间选图结果返回无专门测试；详情页 fish_id 参数名合并后核对（Task 8 详情页确用 fish_id）。
- Task 8: fix round 1/5 (2 important + 4 minor addressed, 0 open; commits bbdf827..53fc907)
- Task 8: complete (commits a492c7e..53fc907, review clean)
- Task 8: minor (deferred): list 抛错时清空 pendingIds；subscribe 抛错静默；删除弹窗标题含长编号可能截断。
- 合并：claude/mini-koi 上本地合并 t8 → 53fc907（快进）、t9 → 29713a2、t10 → 136bde0。合并后 koi 109/109。t8/t9/t10 worktree 与分支已清理（worktree 里只有拷入的 config.js）。
- Task 2 implementer DONE: 1b8aeb0（新测 12/12；相关 43 过；回归 10 条旧失败去掉改动同样失败）。concerns：建档鱼池检查在幂等命令外（同手工水质写法）；列表全取后自然排序再截 500；counts 不受筛选影响（符合“在养 N · 已建档 M”）；tests/farm -k koi 收集期报错改按文件跑。
- Task 2: complete (commits c5f579e..1b8aeb0, review clean)
- Ruling 6: Task 2 的 Minor 1（fish_row/listing 自守 deleted_at，listing 去掉多余回表）、Minor 2（建档鱼池检查挪进 apply）、Minor 3（测试数据清理）、Minor 6（唯一冲突按 constraint_name 判断）并入 Task 3 派发顺手修——T3 本就改 koi_fish.py，后续 T3/T4 复用 fish_row — 若错：T3 diff 稍大。
- Task 2: minor (deferred): GET 鱼档案 photos.read 预检排在 KOI_ONLY 前（计划定的，同 koi/pools）——最终审查/交付时告知；route_permission 判断冗余；ruff 告警（F811 同现有写法、SQL 超长）。
- Task 3 dispatched: BASE 1b8aeb0，implementer agent a9e3a588770afe065，opus medium（含 Ruling 6 的四项顺手修）。
- Task 3 implementer DONE_WITH_CONCERNS: 2be5b7d（新 7 条 RED→GREEN；fish 三文件 24 过；koi 217 过 1 旧失败）。concerns：同状态 422；参赛年份上限按基地今年；events 新在前；删除权限在 apply 外查；时区用 tx.station_day。
- Task 3: complete (commits 1b8aeb0..2be5b7d, review clean)
- Ruling 7: Task 3 的 Minor 1（detail 取不到时 404 不 500）、Minor 5（update_profile 的 visible_fish 挪进 apply）、Minor 4（events 里范围外鱼池名显示“其他鱼池”）、Minor 2（补“无 photos.void 的员工作废自己录的参赛记录”测试）并入 Task 4 派发 — T4 本就改 koi_fish.py detail — 若错：T4 diff 稍大。
- Task 3: minor (deferred): options 断言无意义的测试行；moved_on 无下限；koi_fish↔koi_fish_records 延迟 import。
- 交付时问用户：改状态时“状态不变只改日期”现回 422（要先改回在养再改）；变动记录按录入时间新在前。
- Task 4 dispatched: BASE 2be5b7d，implementer agent a83a027ab4b0a19cc，opus medium（含 Ruling 7 的四项顺手修 + Task 10 带来的接口 10 核对点）。
- Task 4 implementer DONE: 5c3e8ab（新 19 条过；锦鲤+media 250 过 1 旧失败；photo 3 条旧失败同名）。concerns：新错误码 409 KOI_PHOTO_ASSET_USED；作废照片补体长 404；PhotoRow.unit_name 范围外也显示“其他鱼池”；补体长不限状态和本人；小图在命令事务里同步生成、回滚留文件可复用。
- Task 4 review dispatched (agent a9fe4f2ef233a452f)。Task 5 dispatched 同时进行: BASE 5c3e8ab，implementer agent a1ea3c52a8e383932，只改 src/huahai_iot_admin 健康检查相关（与 T4 修复文件不重叠；若 T4 需修复，等 T5 提交后再派，避免同目录并行写）。
- Task 4 review (5c3e8ab): spec ✅，Needs fixes — Important: 小图生成前 exif_transpose 按原分辨率解码（4800 万像素峰值 469MB，在持锁事务里）。修复轮 1 待 Task 5 提交后发回原实现者（避免同目录并行写），连带 minor 1/2/3/4/6。
- Task 4: minor (deferred): 鱼照片授权不检查公司类型（改回水产后仍可按编号下载）；缺“上传者被移出范围后下载被拒”用例；共享库并发偶发 GCJ02 用例失败。
- 公共约定补：新错误码 409 KOI_PHOTO_ASSET_USED（同一素材已登记到别的鱼）。
- 交付时问用户：补体长不限鱼的状态、不限本人录的。
- Task 5 implementer DONE: 88665e1（健康测试 19 过 1 跳过；tests/admin 13 旧失败同名）。接线 create_admin_app→install_operations_routes→system_health_snapshot 用农事 private_storage_root。疑虑：接口只有 HEALTHY/ATTENTION/UNVERIFIED，九成也用 ATTENTION，靠 reason_code DISK_USAGE_CRITICAL + message“严重：…”区分。
- Task 5: complete (commits 5c3e8ab..88665e1, review clean)
- Task 5: minor (deferred): 数据库探针超时时磁盘一项不做真实检查（可一行改）；statvfs 无超时保护（本地盘可接受）；测试 patch 全局 os.statvfs。
- 交付时问用户：九成磁盘在健康页状态列仍显示“需关注”，只在证据列写“严重：…”；要状态列显示“严重”需加新状态词并改 admin-web。
- Task 4 修复轮 1：de7a318（Important+6 minor）。主控追加一条：像素上限应按 draft 后尺寸判断（否则 4800 万像素 JPEG 无小图，违背 R6），已发回同一实现者，完成后一起复查。
- Task 4: fix round 1/5 (1 important + 6 minor + 主控追加 1 addressed, 0 open; commits 88665e1..962ae83)
- Task 4: complete (commits 2be5b7d..962ae83 不含 88665e1, review clean)
- Task 4: minor (deferred): 反方向挂用——鱼照片素材登记后被挂到普通记录仍可绕开“删除/作废 404”（考虑把鱼照片分支提前）；素材被别处用过时文案“这张照片已经登记过了”不准；962ae83 后未重跑全量锦鲤回归（最终验收跑）。
- Task 6 dispatched: BASE 962ae83，implementer agent ae3d9a1eb6f754401，opus medium（文档）。
- Task 6 implementer DONE: b3eb5b8（只改 DEPLOYMENT.md）。
- Task 6 review (b3eb5b8): Needs fixes — Important: 旧代码+044 窗口后果写错（实际漏出的是职责项 koi_fish、所有公司可见、平台职责设置保存可能 422）。修复轮 1 已发回。另：小程序配旧后端时“我的鱼”行为待 Task 11 核。
- Task 6: fix round 1/5 (3 minor addressed, 1 important partly — 实为静默删 koi_fish 默认而非 422; commits b3eb5b8..a5e9c7d)。修复轮 2 已发回。
- Task 6: fix round 2/5 (important addressed, 0 open; commits a5e9c7d..6339796)
- Task 6: complete (commits 962ae83..6339796, review clean)
- 本机预览后端已用新代码重启（后台任务 bwl48yra7，127.0.0.1:8941，scratchpad/koi-view/serve.py）。
- Task 11 dispatched: BASE 6339796，agent aa452d31fb8e50f43，opus medium（验收；预览公司留 3 条样例鱼给用户看；性能测在单独公司）。
- Task 11: complete (2304d9a 验收记录；Step1–4 通过；性能 200 鱼×3 照片列表 0.09–0.24s；缺陷仅 L1 删除先 403 后范围、L2 配旧后端提示不明、L3 040 旧测试)。验收文档本身并入最终审查范围。
- Final review dispatched: backend bea325e..2304d9a + miniapp e7d6230..136bde0，agent a5a4bbe10300db9df，opus xhigh。
- Final review: With fixes — I1（锦鲤“我的鱼”菜单不看 photos.read，403 会被弹回登录页；can_delete 未要求 manage）；Task 9 saving 成功后复位须合并前修。Minor M1–M8 及台账 triage 见审查。
- Ruling 8: 修复波纳入 I1、Task 9 saving、M2（前端拦“状态不变只改日期”，后端不改）、M4、M6、L2、M1、M8、L3；不纳入 M3（离线照片补传遇鱼已离场/删除——需用户定是否放行）、M5（列表懒加载，后续）、M7（manage 标签，后续）— 修复面控制在低风险项 — 若错：M3 期间这类照片停在“需核对”。
- Final fix wave dispatched（单个修复 agent，opus medium）。
- Final fix wave: backend bc544a1、miniapp b718d24（后端 45+9 过；小程序 koi 120 过、全量 61 旧失败同名）。
- Final fix re-review: Approved（10 条 ADDRESSED）。
- Parked — N1 换池“今天”按当前池时区而后端按目标池时区（仅跨时区基地午夜前后 422）— Ruling: 真实但无下游依赖，留待后续一行修 — 若错：跨时区基地午夜前后换池偶发报错。
- Parked — N2 三个表单成功后若 navigateBack/redirectTo 失败按钮停在“正在保存…” — Ruling: 这三页只从详情/列表进入，实际碰不到，留待后续加 fail 兜底。
- Parked — M3 离线照片补传时鱼已离场/删除停在“需核对”且无处理入口 — Ruling: 是否放行“拍时还在养”的照片属业务取舍，交用户定。 → 用户定：放行拍时在养的照片（已实现，提交见本行所在的提交 `feat(koi): 离场前拍的鱼照片离场后仍可补传登记`；一个提交写不进自己的 SHA）
- Parked — M5 鱼列表小图不按可见区懒加载（500 条首开约 1000 请求）— Ruling: 后续优化。
- Parked — M7 permissions.py 通用动作 manage 标成“管理鱼档案” — Ruling: 后续改专用动作名。
- 第 2 步完成：后端 claude/koi-channel bea325e..bc544a1；小程序 claude/mini-koi e7d6230..b718d24。均未推送、未部署。
