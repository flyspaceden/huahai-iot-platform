# 验收清单：说“完成”之前做什么

哪一档做哪几项，看 `docs/operations/release-tiers.md` 第三节的“验收”一行；这里写每一项怎么做。

只看这次改到的页面和主流程，不逐页重测（力度服从 `CLAUDE.md` 的“不要过度测试”）。每项附截图或命令输出；做不到的写“没验证”和原因。

## 一、在本机启动

下面三种 2026-12-26 都从零跑通过。都在自己的 worktree 里做，第一次先装依赖：

```bash
uv sync --frozen --extra dev
(cd admin-web && npm ci)
```

### A. 完整后台：真接口加本机数据库，约 30 秒

查数据、换身份用这个。端口是固定的，同一时间只能一个任务用，先看有没有人在用：

```bash
lsof -nP -iTCP:55461 -iTCP:8942 -iTCP:4192 -sTCP:LISTEN
```

有输出就等它用完，不要停、不要删别人的（`docker ps` 里的容器名就是那个工作目录的名字）。没有输出就依次建库，造两家测试公司、三口塘和五个账号，起接口，起网页；后两个要一直开着：

```bash
HUAI_TEST_PG_NAME="$(basename "$PWD")-pg" HUAI_TEST_PG_PORT=55461 scripts/dev/live_test_db.sh up
.venv/bin/python scripts/dev/seed_local_backend.py
PYTHONPATH=src .venv/bin/python scripts/farm/run_local.py --admin
(cd admin-web && VITE_ADMIN_MODE=api VITE_ADMIN_LOCAL_API=http://127.0.0.1:8942 npx vite --host 127.0.0.1 --port 4192 --strictPort)
```

`up` 报容器重名，是自己上次没收拾，把 `up` 换成 `reset`。

打开 `http://127.0.0.1:4192`（写 `localhost` 会被接口拒绝），点“账号密码登录”。每个页面第一次打开要等几秒。账号密码在 `.local/farm-dev/local-admin.json`，不进 git，也不贴进对话、PR 和截图。

| 账号 | 是谁 | 用来看什么 |
|---|---|---|
| `platform` | 平台超级管理员 | 两家公司都能看 |
| `owner` | 第一家公司的老板 | 正常使用 |
| `viewer` | 第一家公司的现场员工 | 能看塘，不能建塘 |
| `screen` | 第一家公司的大屏账号 | 只能进大屏 |
| `other_owner` | 第二家公司的老板 | 看不到第一家公司的任何东西 |

用完停掉接口和网页，再删库：

```bash
HUAI_TEST_PG_NAME="$(basename "$PWD")-pg" scripts/dev/live_test_db.sh down
```

### B. 演示后台：假数据，几秒

只看界面和菜单时用。账号写在登录页上。

```bash
(cd admin-web && VITE_ADMIN_MODE=demo npx vite --host 127.0.0.1 --port 4562 --strictPort)
```

### C. 页面样张：给排版检查用

开着 B，再开样张和一个无界面的 Chrome：

```bash
(cd admin-web && VITE_ADMIN_MODE=api VITE_FARM_LOCAL_TEST=true npx vite --host 127.0.0.1 --port 4561 --strictPort)
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --remote-debugging-port=9461 --user-data-dir="$(mktemp -d)" about:blank
```

## 二、五项检查

**1. 数据对不对。** 挑这次改到的一两个数，页面、接口、数据库三处要一样，单位和时间也看。没有数据就显示没有数据，不补造。查本机库：

```bash
docker exec "$(basename "$PWD")-pg" psql -U postgres -d huahai_farm_local_20261015 -c "select name from farm.production_units"
```

**2. 找得到、点得动。** 从首页菜单一路点进去，不直接输地址；把主要操作做完一遍，刷新后结果还在；浏览器控制台没有新报错。

**3. 排版。** 只跑改到的页面，每页约半分钟，会在 1920、1440、1280、1100、390 五个宽度下打开各个页签、抽屉和对话框：

```bash
node scripts/dev/layout_audit_matrix.mjs --only people
```

- 页面名见脚本里的 `pages`；新页面先加进去。
- 只算这次新增的问题。main 上已知两处（2026-12-26，修好就删掉这条）：`people` 的“大屏幕”账号列表在 1100、1280 宽时，长登录名压到旁边一列；`screen` 在 1280 宽时，特别长的基地名被截断，鼠标停上去也看不到全名。
- 报“找不到按钮”，多半是页面改了、脚本没跟上，顺手改 `scripts/dev/layout_audit_states.js`。

**4. 换身份看。** 不只看菜单藏没藏，还要用没有权限的账号直接请求接口。至少试两个：`other_owner` 读第一家公司的数据，`viewer` 做一次只有老板能做的操作。请求要带 `Origin: http://127.0.0.1:4192`；写操作再带登录返回的 `csrf_token`（请求头 `X-CSRF-Token`）。

只看到 403 不算通过，要看返回里的 `reason_code`：`SCOPE_FORBIDDEN`、`FUNCTION_FORBIDDEN`、`SCREEN_ONLY` 才是权限拦住的，查别家公司的单条资料返回 404 也对；`ORIGIN_DENIED`、`CSRF_REQUIRED`、`CSRF_INVALID` 是请求没带对，等于没测到。

**5. 上线后再看。** `deploy.py` 只证明服务起来了，不证明页面对。打开线上页面，用真实数据把第 1、2 项再走一遍：

- 只看不改：不在线上造测试数据，不点会发通知、动设备的按钮。
- 需要登录时，请用户在浏览器里登录一次，不向用户要密码。15 分钟不动会退出，先列好要看的页面，一次看完。

**有迁移的，另外演练一次。** 在本机库执行、退回、再执行，三次都不报错才算过。退回脚本在 `sql/baseline/next/rollback/`，例如：

```bash
docker exec -i "$(basename "$PWD")-pg" psql -U postgres -v ON_ERROR_STOP=1 -q -d huahai_farm_local_20261015 < sql/baseline/next/rollback/156_audit_event_page_down.sql
```

## 三、怎么汇报

- **做了、没做、没验证**：各一两句，附截图或输出。
- **最难退回的是哪个改动**，怎么退。
- **替用户做了哪些决定**：小偏差，还有方案没写明的地方。
