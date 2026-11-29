# 保险公司查看授权第 3 期 本机验收记录（2026-11-29）

状态：**合并、合并期待办、封闭性测试扩展、相关测试（第 1–3 节）已完成；本机验收（计划 Task 6 Step 4）已完成（2026-11-29，结果见第 4 节；最终审查修复已合入）。未部署。**

对应设计与计划：`docs/plans/INSURER_ACCESS_DESIGN_20261128.md`（§9.3、§12.2 五、§8、§16）、`docs/plans/INSURER_ACCESS_PHASE3_PLAN_20261129.md`。
部署说明：`docs/DEPLOYMENT.md` 第 16.7 节。

---

## 1. 合并

### 1.1 平台仓库 `claude/insurer-access`（合并前 @8e3c13b，已含第 2 期全部）

全部 `git merge --no-ff`，没有冲突：

| 分支 @ SHA | 合并提交 | 说明 |
|---|---|---|
| claude/insurer-p3-farm @07974b5 | c10b5f7 | 内含 p3-db 的 c836451、8deae1f 和 p2-media |
| claude/insurer-p3-admin @41a89c8 | 64daac0 | 内含 p3-db 与它自己改过的 075（`qr_login_poll` 多返回 `insurer`） |
| claude/insurer-p3-web @5bbce1c | 026cc97 | |

合并后核对：`sql/baseline/next/075_insurer_screen.sql` 与回退文件和 `claude/insurer-p3-admin` 的版本逐字一致（`git diff` 为空）。农事 nginx 示例只多了 geometries 一行（第 33 行）。没有合入任何第 4 期分支。

### 1.2 小程序仓库 `claude/mini-insurer`（合并前 @07ee0b4）

claude/mini-insurer-qr @73ba4e0 → 2ce3c16，没有冲突。

### 1.3 测试库

55853（容器 huahai-insurer-pg16-c，原执行到 074）：执行了合并后的 075（无 ERROR），之后 `farm.insurer_preview(uuid)`、`iam.insurer_screen_accounts`、`admin_rpc.insurer_screen_identity(uuid)` 都在。

## 2. 合并期待办（台账裁定交给本任务的，每条一个提交）

| # | 提交 | 内容 |
|---|---|---|
| 0 | 5d4c632 | 合并带来的：封闭性用例的路径模板认 `{station_id}`（第 3 期新路由 geometries），只开档案时 geometries 可读 |
| 1 | ed393b1 | 第 1 期在 `api.py` 的 `/insurer/me`、`/insurer/units` 也认 `as_insurer`：经 `insurer_api.Ctx.who`（即 `insurer_access.resolve`），平台超管按预览返回，别人 / 编号不合法 / 保险公司不存在 404；不带参数时行为不变 |
| 2 | e87d794 | `insurer_access.view_by_company`：`as_insurer` 有值但不是平台超管时直接 `fail()`（404） |
| 3 | 1d42669 | 预览事务身份 `_preview_actor` 显式把 `platform_permission_admin`、`owner_permission_admin`、`trusted_company_permission_owner` 置 False |
| 4 | 765878e | `tests/farm/test_insurers_070_postgres.py` 的 `LATER_DOWNS` 最前面加 075 回退一行；071、072、074、075 的往返用例在常驻 075 的库上本来就通过，不用改 |
| 5 | 8718adf | 封闭性用例扩一条（见 3.1） |
| 6 | 3ecc16c | 平台超管带 `as_insurer` 逐类读（见 3.2） |
| 7 | （第 6 步文档提交） | `docs/DEPLOYMENT.md` §16.7 |

## 3. 测试

### 3.1 封闭性测试扩展（Step 2）

`tests/farm/test_insurer_routes_closed_postgres.py::test_as_insurer_is_404_for_everyone_but_platform`：给 pond_a 开全部种类（对照：保险人员不带参数能读），然后由保险人员本人（小程序、电脑）、养殖公司超管（电脑，非平台）、养殖公司的人（公司会话、身份级会话）对路由表里每个 `/insurer/` 路由带 `as_insurer` 请求 → 全部 404。文件下载用平台超管预览时换到的凭据（凭据里记着 `as_insurer`）。
RED（修第 1 条之前）：7 处不是 404——保险人员本人的 `/insurer/me`、`/insurer/units` 200，三类养殖公司身份的 `/insurer/units` 200。修后通过。

### 3.2 平台超管预览逐类读（合并期待办第 6 条）

`tests/farm/test_insurer_preview_postgres.py::test_platform_preview_reads_every_screen_category`：平台超管电脑会话带 `as_insurer`，开全部种类时 `me`（保险公司编号和名称）、`units`（只有 pond_a）、`home`（只有 pond_a）、`alerts`、`readings`、`ai`、`records`、`weather`、`documents` 都 200；只开档案时 readings、ai、records、weather、documents 五类 404。
RED（第 1 条之前）：`/insurer/me?as_insurer=…` 404。修后通过。

### 3.3 相关测试（Step 3，各跑一次；全量在第 4 期合完后统一跑）

| 部分 | 命令 | 结果 |
|---|---|---|
| 平台 pytest | `uv run python -m pytest tests/farm/test_insurer_*.py tests/admin/test_insurer_*.py tests/admin/test_qr_login_postgres.py tests/admin/test_login_records_postgres.py tests/farm/test_insurers_070_postgres.py -q` | 119 passed |
| admin-web vitest | `VITE_ADMIN_MODE=demo npx vitest run src/insurerScreen src/insurers src/App.qrLogin.test.tsx src/App.permissions.test.tsx` | 4 个文件 24 passed |
| admin-web | `npm run typecheck`、`VITE_ADMIN_MODE=api npm run build` | 都通过 |
| 小程序 | `node --test tests/insurer-*.test.cjs` | 36/36 |

## 4. 本机验收结果

验收子代理（只验不修），2026-11-29，平台 `b668948`、小程序 `9c882c7`、测试库 55853。后端用真实接口（FastAPI TestClient 起真实农事和后台应用，`huahai_farm_runtime` / `huahai_admin_login` 真连库）；保险大屏在本机 vite（API 模式）+ Claude 内置浏览器里走查；小程序在 node 里加载真实页面和真实 `services/*.js`，只换 `wx`，接口打本机农事服务。脚本和逐条证据（`evidence/*.json`）在会话临时目录，没进仓库；完整报告：`.superpowers/sdd/INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129/acceptance-p2-4-report.md`。
造数据的替代：微信换码（code→openid）用本机替身；预警用“插入预警行 + 写处理记录”造（与评价器写法相同）；增氧建议造数据时临时关了建议审核触发器。

**结果：按清单 6 / 6 通过；走查时另发现保险大屏 2 个界面问题（不通过项），上线前要修。**

| # | 条目 | 结果 | 要点 |
|---|---|---|---|
| 1 | 扫码登录落在 `/screens/insurer` | 通过 | 本机用真实 scan / confirm 两步，浏览器自动进 `/screens/insurer`，顶栏是保险公司名称，只列有授权塘的东平基地（西平不出现）；`function_access.surface_mode=INSURER_SCREEN` |
| 2 | 两口塘不同种类，右栏只出开放的块；无阈值、人名 | 通过 | 全部可看的塘右栏有读数 / 设备 / 预警 / AI / 报告和检测资料；风险预警的塘没有报告和检测资料；整页搜认领人、阈值文字、养殖公司人员和保险人员姓名、手机号、供应商、盒子编码 0 命中 |
| 3 | 改地址回保险大屏；直接请求 403 | 通过 | `/organizations`、`/screens`、`/insurers` 都回到 `/screens/insurer`；页面里直接 fetch 后台四个接口和农事 `/me/companies` 全部 403 `INSURER_SCREEN_ONLY` |
| 4 | 平台超管预览 | 通过 | 后台“保险公司”页点“预览大屏”打开 `/screens/insurer?as_insurer=…`，有“预览：按 … 的授权显示”和“关闭预览”，内容与这家保险公司的人看到的一致；接口层预览 `/insurer/home` 与本人完全相等（本机嵌入浏览器把新标签页开在了当前页，地址和内容正确） |
| 5 | 收回授权一分钟内消失；停用提示重新登录 | 通过 | 收回后下一次自动刷新（60 秒一次）塘就从清单、范围图、预警里消失；停用后不到 40 秒大屏回到扫码登录页；接口层停用后 401 |
| 6 | 养殖公司的人扫码登录照旧 | 通过 | 养殖公司超管扫码后进普通管理后台；`surface_mode=BACKEND_AND_SCREEN`，`/organizations` 200 |

发现的问题（不通过项）：

1. 保险大屏“读数”块的趋势永远显示“这段时间没有数据”：`readings/series` 返回的 `v` 是字符串（如 `"6.5"`，实测 48 点），`admin-web/src/insurerScreen/InsurerPondPanel.tsx` 的 `Trend` 用 `Number.isFinite(point.v)` 把字符串全滤掉（`insurerScreen.api.ts:42` 把 `v` 定成 number，演示数据也是数字，所以测试没发现）。小程序会转数字，不受影响。
2. 保险大屏显示英文状态码：`InsurerPondPanel.tsx:100` 和 `InsurerScreen.tsx:144` 直接显示 `display_state`，界面上是 `溶解氧 · CLAIMED`、`OPEN · 11-30 04:33`，不符合“界面全中文，不出现技术词”（小程序显示“进行中 / 养殖方处理中 / 已恢复 / 已结束”）。

## 5. 上线前闸门与遗留

- 075 在生产备份演练库（55859）上执行、回退、再执行各一遍，前后核对 `farm._history_contract_ok()` 为真；演练库上实测一次“现有养殖公司成员扫码登录”仍然成功（075 改了扫码的三个函数）。要用户授权。
- 上线顺序：数据库 070–074 → 075 → 后端和后台（后台启动检查要求 075 已执行）→ 小程序上传（各步都要用户单独授权）。
- 回退 075 必须连代码一起回退，且会停用全部保险电脑账号（见 `docs/DEPLOYMENT.md` §16.7）。
- 各任务审查留下的 Minor 见 `.superpowers/sdd/INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129/progress.md`，留给终审。
