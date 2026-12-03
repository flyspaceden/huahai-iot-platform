# 固定发布脚本 `scripts/release/deploy.py`

把以往逐步手工执行的发布（例：`docs/plans/RELEASE_20261203_SPECIES_RUNBOOK.md` B0–B5、B7）固定成一个脚本：后端换 release（systemd drop-in）和后台网页（增量上传 + 换 `index.html`），每次自动快照，切换后检查不通过就自动回滚。

**数据库迁移、nginx 白名单、小程序上传仍是人工步骤**（原因见最后一节）。

## 什么时候用

- 要把 `origin/main` 上的后端代码（`src/`、`scripts/`）或后台网页（`admin-web/`）发到生产。
- 依赖（`pyproject.toml` / `uv.lock`）有变化时**不能用**：共用 venv 要人工处理，脚本会拒绝。

## 前置条件

- 在仓库根目录执行，Python 3 标准库即可（测试需 pytest 或 unittest）。
- 本机 `~/.ssh/aimaimai_deploy` 能登录边缘服务器；边缘上 `/etc/huahai-ops-ssh/id_ed25519` 能登录物联网服务器，`huahai-ops` 可 `sudo -n`。
- 工作区干净，`HEAD` 等于 `origin/main`（脚本会先 `git fetch`）。
- 线上 RELEASE-SHA 必须是 `HEAD` 的祖先（否则说明线上有 main 里没有的改动，先合进 main）。
- 发网页需要本机 `npm`（脚本会 `npm ci` + `npm run build:api`）。
- 主机、用户、私钥路径、域名、目录都是 `deploy.py` 顶部的 `Config` 常量，可用环境变量覆盖（如 `HUAHAI_EDGE_HOST`、`HUAHAI_ADMIN_DOMAIN`、`HUAHAI_SETTLE_SECONDS`）。脚本里没有任何密码。

## 命名

`--name` 是短名（小写字母/数字/短横线），`--date` 默认今天（YYYYMMDD）。`tag = <日期>-<短名>`：

| 东西 | 位置 |
|---|---|
| release | 物联网 `/opt/huahai-iot-releases/farm-<tag>/platform`（含 `RELEASE-SHA.txt`） |
| 安装包与 api.env | 物联网 `/data/import/farm-20261107/release-<tag>/`（`release-slim.tgz`、`api.env` 只有一行 `PYTHONPATH=<release>/src`） |
| drop-in | 11 个目录各一份：目录里排序最后那个文件的前导 z 串再多一个 z + `-<短名>-<日期>.conf` |
| 备份 | 两台各 `/var/backups/huahai-release-<tag>/`（目录 700、文件 600） |

跨天回滚时要带上发布当天的 `--date`。

## 子命令

所有远程动作都是“本机生成好的 bash 脚本经 stdin 传给 `bash -s`”（物联网上是 `sudo -n bash -s`），不拼多层引号。

### `check`（只读）

```bash
python3 scripts/release/deploy.py check [--migrations-applied] [--nginx-done] [--deploy-reviewed]
```

探测物联网（huahai-iot-admin 工作目录、RELEASE-SHA、10 个单元是否同一 release、11 个 drop-in 目录最后的文件、当前 api.env），核对 git，列出线上..HEAD 的改动并分类：

| 改动 | 处理 |
|---|---|
| `src/`、`scripts/` | 需要 `backend` |
| `admin-web/` | 需要 `web`（后端改动要先上，网页后上，§15.3） |
| `sql/` | 必须先人工迁移，再加 `--migrations-applied` |
| `deploy/` 下 nginx 相关 | 必须先人工改两层 nginx，再加 `--nginx-done` |
| `deploy/` 下其他（单元 / env 示例） | 人工核对线上单元和 env，再加 `--deploy-reviewed` |
| `pyproject.toml`、`uv.lock` | 拒绝 |
| 其他（`docs/`、`tests/` 等） | 不进安装包，忽略 |

### `backend`

```bash
python3 scripts/release/deploy.py backend --name <短名>          # dry-run：只读探测 + 本机打包 + 打印远程脚本
python3 scripts/release/deploy.py backend --name <短名> --yes    # 真正执行
```

先自动跑 `check`。然后：

1. 本机 `git archive` 精简包（`deploy pyproject.toml README.md scripts sql src uv.lock`），算 sha256。
2. 物联网建上传目录（目录、release、备份目录任一已存在就停）；经两跳 ssh 的 stdin 上传 `.part`。
3. 物联网一个脚本完成：核对线上与探测时一致（工作目录、SHA、每个 drop-in 目录最后的文件）→ 改名并校验 sha256 → 解包到 release（root、无 `__pycache__`/`._*`）→ 写 `RELEASE-SHA.txt` → `uv.lock`/`pyproject.toml` 与线上逐字节相同 → 写 api.env（线上 api.env 除 PYTHONPATH 外还有别的键就停）→ 共用 venv `-B` 导入预检 → 备份（drop-in 清单、`/etc/systemd/system/huahai-*` 打包、单元状态、NRestarts、契约、`release-before.txt`）→ 写 11 个 drop-in（清单 `dropins-<短名>.txt`），每个都必须是目录里排序最后 → `daemon-reload` → 10 个单元 `DropInPaths` 最后一项是新文件、`WorkingDirectory` 是新目录 → 重启 10 个单元（模板 `@` 不重启）→ 检查。
4. 切换后检查（取自 runbook B3.3 / B7）：10 单元 active、NRestarts 不涨（以刚重启完的值为基准）、进程 cwd 是新目录、PYTHONPATH 含新目录 `src`、`healthz` 200、`journalctl --since 重启时刻` 无 `CONTRACT_REQUIRED|MIGRATION_REQUIRED|Traceback|KNOWLEDGE_UNAVAILABLE`、`systemctl --failed` 无 huahai、evaluate 进程 1 个、`huahai-history-indexer` active、契约前后一致；等 30 秒再复查单元、healthz、journal。
5. 打印可贴进部署记录的摘要。

### `web`

```bash
python3 scripts/release/deploy.py web --name <短名> [--yes]
```

先自动跑 `check`（还有后端改动没上线就拒绝）。`--yes` 时：本机 `npm ci` → `npm run build:api` → 构建后工作区仍干净、无 `._*` → 边缘备份 `index.html`、文件清单、旧入口 → `COPYFILE_DISABLE=1 rsync --ignore-existing --exclude /index.html --exclude '._*'` 增量上传 → 传 `index.html.new` → 边缘核对（index 自备份后没被改、属主改回 root、无 `._*`、新 index 引用的 `assets/*` 全在、入口名等于本机构建）→ 原子换 `index.html` → 本机公网取 `https://iot-admin.huahainongke.com/`，入口 js 等于新构建且返回 200。

### `rollback`

```bash
python3 scripts/release/deploy.py rollback backend --name <短名> [--date YYYYMMDD] [--yes]
python3 scripts/release/deploy.py rollback web     --name <短名> [--date YYYYMMDD] [--yes]
```

同样默认 dry-run。

- 后端：按 `dropins-<短名>.txt` 删除本次新 drop-in（只删 `/etc/systemd/system/huahai-*.service.d/*.conf` 下的）→ `daemon-reload` → 重启 10 个单元 → 核对全部回到 `release-before.txt` 里的旧目录、healthz 200。上一版 drop-in 一直保留，所以删掉新的就回到旧版。
- 网页：把备份的 `web-index.before.html` 放回（旧 hash 资源都还在），公网核对入口回到旧值。

## 失败时自动做了什么

| 失败位置 | 自动处理 |
|---|---|
| 检查 / 打包 / 建目录 / 上传 / 解包 / 预检 / 备份 | 直接停，线上没变（只多了新目录或备份文件） |
| 写 drop-in 后、重启前 | 删除已写的新 drop-in，`daemon-reload`；服务没重启 |
| 重启后任何检查不通过 | 删除新 drop-in → `daemon-reload` → 重启 10 单元 → 核对回到旧目录 |
| 网页：换 `index.html` 前 | 删 `index.html.new`，线上入口没变（新增的 hash 文件留着无害） |
| 网页：换后边缘核对或公网核对不通过 | 放回备份的 `index.html` |

自动回滚本身失败时，摘要会写“需人工处理”，按下一节手动回滚。

## 手动回滚（脚本不可用时）

物联网 root shell（`V=/var/backups/huahai-release-<tag>`）：

```bash
xargs rm -v < "$V/dropins-<短名>.txt"
systemctl daemon-reload
systemctl restart huahai-iot-admin
systemctl restart huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather \
                  huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis
cat "$V/units-before.txt"   # 对照：cwd 应回到这里的旧目录
```

边缘 root shell：

```bash
cp /var/backups/huahai-release-<tag>/web-index.before.html /var/www/huahai-iot-admin/dist/api/index.html
chown root:root /var/www/huahai-iot-admin/dist/api/index.html; chmod 644 /var/www/huahai-iot-admin/dist/api/index.html
```

整套 systemd 目录还可以从 `$V/systemd-before.tgz` 对照恢复。release 目录、上传目录回滚后留着不删。

## 为什么迁移和 nginx 仍然手动

- **数据库迁移**：每次的迁移顺序、前置只读核对、回退 SQL 都不同（见 `docs/DEPLOYMENT.md` 第 10.x、15.2、16 节各自的“顺序 / 回退”），有的不可回退、需要先做全库备份（第 11 节备份、第 12 节恢复演练）。脚本不执行 SQL，只在 `sql/` 有变化时要求 `--migrations-applied` 表示人已按文档做完。迁移一般在换代码之前。
- **nginx**：白名单分边缘（宝塔 nginx）和中继两层，要插在指定 map 的指定行后面，两层都 `nginx -t` 通过才 reload（例：runbook B4、`docs/DEPLOYMENT.md` §15.3 第 3 条、§16.3）。位置判断靠人看现场更稳。先加白名单是无害的（旧代码对新路径返回 404），所以可以先做 nginx 再跑 `backend`。
- **依赖 / 单元文件**：共用 venv 和单元文件变更影响所有 release，脚本一律拒绝或要求人工确认。
- 数据库、TDengine 的备份恢复与升级见 `docs/DEPLOYMENT.md` 第 11–13 节；发布顺序见 §15.3 第 6 条（后端 → nginx → 网页 → 小程序）。

## 测试

```bash
python3 -m pytest scripts/release/test_deploy.py -q
# 或：python3 -m unittest discover -s scripts/release -p 'test_*.py'
```

只测纯函数：drop-in 文件名、改动分类、闸门（干净 / origin/main / 祖先 / 标志）、生成的远程脚本含关键步骤和回滚且 `bash -n` 通过、两跳命令无嵌套引号。不连任何服务器。
