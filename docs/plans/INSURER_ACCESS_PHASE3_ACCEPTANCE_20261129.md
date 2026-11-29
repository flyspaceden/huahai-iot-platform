# 保险公司查看授权第 3 期 本机验收记录（2026-11-29）

状态：**合并、合并期待办、封闭性测试扩展、相关测试（第 1–3 节）已完成；本机验收（计划 Task 6 Step 4）待验收子代理填写。未部署。**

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

待验收子代理填写。

## 5. 上线前闸门与遗留

- 075 在生产备份演练库（55859）上执行、回退、再执行各一遍，前后核对 `farm._history_contract_ok()` 为真；演练库上实测一次“现有养殖公司成员扫码登录”仍然成功（075 改了扫码的三个函数）。要用户授权。
- 上线顺序：数据库 070–074 → 075 → 后端和后台（后台启动检查要求 075 已执行）→ 小程序上传（各步都要用户单独授权）。
- 回退 075 必须连代码一起回退，且会停用全部保险电脑账号（见 `docs/DEPLOYMENT.md` §16.7）。
- 各任务审查留下的 Minor 见 `.superpowers/sdd/INSURER_ACCESS_PHASE2_4_SCHEDULE_20261129/progress.md`，留给终审。
