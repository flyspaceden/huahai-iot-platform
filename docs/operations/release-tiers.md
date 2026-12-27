# 改动分档与发布规则（L0 / L1 / L2）

本文决定“一个改动走多重的流程”。审查与测试的力度始终服从 `CLAUDE.md` 的“不要过度测试”：只证明主流程和权限安全。

## 一、分支规则：线上来自 main

- 线上必须始终是 main 的祖先；main 上可能有已合并未发布的改动。改动一律在短期分支（`claude/…`、`codex/…`）上做，从最新 `origin/main` 开干净 worktree。
- 流程：分支开发 → 开 PR（填模板）→ CI 通过 → 合并到 main → **只从 main 的 HEAD 发布**。不再从功能分支直接发布。
- 一个逻辑改动一个 PR；提交信息用 `type(scope): 描述`。
- L2 合并后接着发布，别长期挂着：上线之前，下一次发布（哪怕只是别人的 L0/L1）会被 `deploy.py` 的 L2 闸门拦住。闸门列出的每个 L2 都要在对应 PR 里查到用户同意**上线**的记录（只改规则、CI 这类不影响线上的，查到同意合并就行），而且它要的迁移、nginx 都已做完，才能加 `--l2-approved`。查不到，或者是别的任务还没做完的，停下来问用户。
- **发布前祖先检查**：线上 `RELEASE-SHA` 必须是 main HEAD 的祖先（或相等），否则说明有别的会话发布过 main 之外的提交，停下来先把它合进 main。由 `scripts/release/deploy.py check` 执行，手工等价命令：

  ```bash
  git fetch origin && git merge-base --is-ancestor <线上RELEASE-SHA> origin/main && echo 可以发布
  ```

## 二、判档

拿不准就往高一档。CI 的 `scripts/ci/scope.py` 会在每个 PR 的 job summary 写出机器判档和命中的 L2 路径（按路径，加上代码**新增或删除**行里的鉴权特征：`require(` / `_require(` / `.require(`（`_require(` 也算，例如 `alert_rule_history._require` 是鉴权包装）、`permission_code`、`_FORBIDDEN`、`organization_scopes`、`station_scopes`、`INSURER_`；测试文件不按内容升档）。发布时 `scripts/release/deploy.py` 用同一套规则（路径 + `git diff -U0 <线上>..HEAD` 的增删行）做 L2 闸门；机器判档是**下限**，人只能往高调。唯一例外：机器会把只改文字的 `.tsx` 判成 L1，作者确认只改了文案时可以在 PR 里写明理由按 L0 走。

| 档位 | 定义 |
|---|---|
| **L0** | 只改文案、样式、图片或文档；≤10 个文件；不新增代码文件（新增图片可以）；不碰下面任何 L2 路径 |
| **L1** | 普通功能和修复（不属于 L0，也不碰 L2） |
| **L2** | 命中下面任一项 |

L2 清单：

- `sql/`：迁移、回退脚本、`sql/ops/` 删除脚本
- `deploy/`：nginx、systemd、服务与环境配置
- 权限码与 IAM / 登录 / 会话 / 鉴权相关代码（文件名含 auth、iam、login、session、permission、role、access、security、credential、password、insurer 等，或新增代码行含上面的鉴权特征）
- 设备与网关接入：MQTT、gateway、`firmware/`
- 会给真人发消息的通知：微信服务号、短信、预警推送（alert_delivery、alert_channels、alert_notifications、insurer_notify、oa_binding、wechat 等）
- 依赖变更：`pyproject.toml`、`uv.lock`、`admin-web/package.json`、`admin-web/package-lock.json`
- `.github/`、`scripts/ci/`、`scripts/release/`
- 流程规则文件：`AGENTS.md`、`CLAUDE.md`、`REVIEW.md`、本文

## 三、各档流程

**现在是内部测试阶段**（用户 2026-12-26 定）：平台还没对外开放，只有自己人在用。用户说要给外面的人用时（试用也算），先把规则换回来再开放：这里改用右边一列、删掉“内部测试阶段的细则”，改掉 `AGENTS.md` 第 1 节；用户在 Claude Code 自动模式里放行过上线的，也请用户关掉。

| 什么时候问用户 | 内部测试阶段（现在） | 对外开放后（原来的规则） |
|---|---|---|
| L0 | CI 和验收通过就合并、上线，不用问，做完报结果 | CI 通过即合并；用户请求里已说上线就直接发布 |
| L1 | CI、审查和验收通过就合并、上线，不用问，做完报结果 | CI 通过即合并；用户请求里已说上线就发布，否则先问 |
| L2 开工前 | 先看代码，把会影响方案的问题一次问完，每个带推荐答案；再讲清方案，用户同意后动手 | 完整复述方案，用户同意后动手 |
| L2 合并 | CI、审查和验收通过就合并 | **用户明确同意后**合并 |
| L2 迁移、改 nginx、发布 | 按同意过的方案一路做到上线，不再逐步问 | 用户明确同意；**执行迁移、改 nginx 前再各确认一次** |

内部测试阶段的细则：

- **用户另有交代的，按用户说的做**：说了“只开 PR”“只看看”，就停在那一步；说了“先别上线”，就停在 PR、不合并，因为合进 main 就会被下一次发布带上线。
- **L2 方案写明**：做完用户会看到什么、这次不做什么、改哪些数据库（迁移、备份、怎么退回）、改不改 nginx 和服务配置、怎么发布。
- **同意要留记录**：PR 里写用户哪天同意、原话一句、同意做到哪一步。
- **小偏差还是大出入**：用户看到的结果、业务口径、改哪些数据库、怎么发布，有一样和方案不同就是大出入，停下来问；都没变、只是做法不同就是小偏差，选更稳妥、更好退回的做法，记进 PR。
- **停下来问的情况**：删数据或退不回去的改动、放宽登录或权限、给真人发消息、花钱、和方案有大出入。方案里已经写明并同意的不用再问；只有删数据和退不回去的改动，动手前还要再确认一次。
- **业务规则不清楚**：不算小偏差，哪一档都一样，开工前先问。
- **怎么问**：先把不受影响的部分做完，问题攒在一起问，每个带推荐答案。
- **上线后检查不过**：代码先退回上一版，再告诉用户；数据库回退按第六节先问。
- `docs/DEPLOYMENT.md` 旧章节里的“每一步都要用户同意”是当时的规则，新的发布以本节为准。

各档要做的事（两个阶段一样）：

| | **L0** | **L1** | **L2** |
|---|---|---|---|
| 开发前 | 直接改 | 一句话复述范围 | 见上表 |
| 自测 | 网页 `tsc -b` + 构建（CI 已做） | 只跑相关测试 | 相关测试 + 需要数据库的相关测试本地跑；迁移在本地测试库演练执行和回退 |
| 审查 | 不审 | 一轮，只看主要功能和权限安全 | 深度审查 + 安全审查，最多 3 轮；后续轮次只看新增 diff；第 3 轮仍不过就停下重新评估方案 |
| 验收（做法见 `docs/operations/acceptance.md`） | 看一眼改到的页面；改了样式要查排版；上线后再看一眼 | 核对数据，把改到的流程点一遍；改了网页要查排版；涉及谁能看、谁能改的，换身份看；上线后再看 | 五项都做（没改网页的不用查排版） |
| 记录 | 发布记录 | 发布记录 + 受影响的设计文档 | 发布记录 + `docs/DEPLOYMENT.md` 对应章节（迁移写清回退方式和备份） |

L2 迁移的硬要求：PR 写清回退脚本（`*_rollback.sql`）或“不可回退，只能用备份恢复”；发布前做数据库备份并记下备份位置。nginx 白名单改动边缘和中继两层都要加，两层分别 `nginx -t` 后 reload。

发布用 `scripts/release/deploy.py`（子命令 `check` / `backend` / `web` / `rollback`），说明见 `docs/operations/deploy-script.md`；每次发布记入 `docs/operations/deploy-history.md`。

## 四、CI 做什么、不做什么

`.github/workflows/ci.yml` 在 PR 和推送 main 时运行：

| 改动 | CI 执行 |
|---|---|
| 只有文档（且没有被测试读取） | 只跑分流脚本、发布脚本的单测，不装依赖 |
| `admin-web/`（或它引用的 `src/huahai_iot_admin/data/`、`tests/fixtures/`，或被网页测试读取的文档） | `npm ci`、`tsc -b`、受影响的 vitest（`vitest related`；改依赖/配置/共享数据/被读取的文档时全跑；L0 样式图片不跑）、`npm run build:api` |
| Python 及其他（`src/` `tests/` `scripts/` `sql/` `deploy/` `firmware/` 依赖文件等） | `uv sync`，跑 `tests/` 下除 `tests/farm` 外全部不需要数据库的测试（本地约 2–3 分钟；需要数据库的用例没有连接配置会自动跳过） |

**CI 不覆盖、合并前要在本地跑的：**

- 需要 PostgreSQL 的测试（文件名多带 `_postgres`）。用 `scripts/dev/live_test_db.sh up` 起本地测试库，只跑和改动相关的那几个文件。
- `tests/farm` 全量（约 3300 条、6–19 分钟），只在每期合并后的联调时跑一次。改了 `src/huahai_iot_farm/` 的 L1/L2，本地跑对应的 `tests/farm/test_<模块名>*.py`。
- 遥感相关测试依赖 `deploy/remote-sensing/requirements.lock`（numpy、rasterio），CI 用 `uv run --with-requirements` 临时装上，不改项目依赖。
- 已知既有失败：`scripts/ci/known_failures.txt`（Python，按用例排除）和 `scripts/ci/known_failures_web.txt`（网页，按文件排除）列出 main 上本来就失败的测试，每条写明原因。修好一条就删一条；**不得往里加新失败来让 PR 变绿**。其中疑似真实退化的记在 `docs/operations/known-issues.md` 跟踪。网页单测带 `--retry 1`，因为个别用例（如 `App.refresh.test.tsx`）单独跑也偶发失败。

## 五、热修复

线上出问题也走同一条路，只是快：从 `origin/main` 开 `claude/hotfix-…` 分支 → 只改问题本身 → PR → CI → 合并 → 从 main 发布。按改动本身判档（碰到 L2 路径仍要用户同意）。紧急到等不了 CI 时，先回滚到上一个版本止血，再走正常流程修。

## 六、回滚

- 代码：`scripts/release/deploy.py rollback` 切回上一个 release（用法见 `docs/operations/deploy-script.md`），然后在 main 上 `git revert` 对应提交并走 PR，再按正常流程发布。
- 数据库迁移：不能靠 revert 撤销。按 PR 里写的回退脚本执行，或用发布前的备份恢复；执行前要用户同意。
- nginx：两层都去掉新加的行，分别 `nginx -t` 后 reload。
