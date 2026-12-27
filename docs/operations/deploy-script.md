# 固定发布脚本 `scripts/release/deploy.py`

这个脚本把以往逐步手工执行的发布（例如 `docs/plans/RELEASE_20261203_SPECIES_RUNBOOK.md` 的 B0–B5、B7）固定下来，管两件事：后端换 release（通过 systemd drop-in），后台网页增量上传后换 `index.html`。每次发布前自动备份，切换后检查不通过就自动回滚。

**数据库迁移、nginx 白名单、小程序上传仍是人工步骤**（原因见最后一节）。

## 什么时候用

- 要把 `origin/main` 上的后端代码（`src/`、`scripts/`）或后台网页（`admin-web/`）发到生产。
- 依赖（`pyproject.toml` / `uv.lock`）有变化时**不能用**：共用 venv 要人工处理，脚本会拒绝。

## 前置条件

- 在仓库根目录执行，只需要 Python 3 标准库（跑测试需要 pytest 或 unittest）。
- 本机 `~/.ssh/aimaimai_deploy` 能登录边缘服务器；边缘上 `/etc/huahai-ops-ssh/id_ed25519` 能登录物联网服务器，`huahai-ops` 能用 `sudo -n` 拿 root。
- 物联网服务器要有 `flock`、`systemd-run`；边缘服务器要有 `flock`。边缘没有 `systemd-run` 时改用 `setsid nohup`。
- 工作区干净，`HEAD` 等于 `origin/main`（脚本会先 `git fetch`）。
- 线上 RELEASE-SHA 必须是 `HEAD` 的祖先。不是的话，说明线上有 main 里没有的改动，要先合进 main。
- 发网页需要本机有 `npm`。`admin-web/` 下有 `.env*` 文件（`*.example` 除外）时拒绝构建，本机环境变量里的 `VITE_*` 会在构建前清掉。
- 主机、用户、私钥路径、域名、目录、锁文件都是 `deploy.py` 顶部 `Config` 里的常量，可以用环境变量覆盖，例如 `HUAHAI_EDGE_HOST`、`HUAHAI_ADMIN_DOMAIN`、`HUAHAI_SETTLE_SECONDS`。脚本里没有任何密码。

## 命名

`--name` 是短名（小写字母、数字、短横线），`--date` 默认今天（YYYYMMDD）。下表中 `tag = <日期>-<短名>`：

| 东西 | 位置 |
|---|---|
| release | 物联网 `/opt/huahai-iot-releases/farm-<tag>/platform`（含 `RELEASE-SHA.txt`） |
| 安装包与 api.env | 物联网 `/data/import/farm-20261107/release-<tag>/`。`api.env` 只有一行 `PYTHONPATH=<release>/src` |
| drop-in | 11 个目录各一份（10 个单元 + 模板 `huahai-farm-quality-reports@`），可选单元每装一个再多一份（见“可选单元”）。文件名 = 目录里排序最后那个文件的前导 z 串再多一个 z，后接 `-<短名>-<日期>.conf` |
| 备份 | 两台服务器各一个 `/var/backups/huahai-release-<tag>/`（目录 700、文件 600） |
| 运行记录 | 备份目录里的 `<步骤>-<时间>.sh/.log/.pid/.done`（`.done` 里是退出码） |

跨天回滚或查看结果时，要带上发布当天的 `--date`。

## 执行方式（为什么本机断网也安全）

- 所有远程动作都是本机先生成 bash 脚本，再经 stdin 传给 `bash -s`（物联网上是 `sudo -n bash -s`），不拼多层引号。ssh 带 `ServerAliveInterval=15`、`ServerAliveCountMax=4`。
- **会改线上的主脚本**（后端切换、网页换入口、两种回滚）的执行方式：
  - 先把整段脚本写进服务器的备份目录。
  - 物联网上用 `systemd-run --collect` 在服务器上脱离会话执行；边缘上也用 `systemd-run`，没有的话用 `setsid nohup`。
  - 脚本的输出写进 `.log`，结束时写 `.done`。本机只是跟随日志。
  - 本机 Ctrl-C、断网或合盖，只会断掉“跟随”这一步。服务器上的脚本照样执行完；失败时照样自动回滚。
  - 重新连上后，用 `status` 子命令查看结果。
- **发布锁**：所有会改线上的脚本（包括建目录、网页备份）开头都会 `flock -n /run/lock/huahai-release.lock`。拿不到锁就停，两台服务器各有一把。
- 失败处理钩子 `on_exit` 第一条语句先取退出码，紧接着 `set +e`，保证回滚过程不会因为中途某条命令出错而被打断。

## 子命令

### `check`（只读）

```bash
python3 scripts/release/deploy.py check [--migrations-applied] [--nginx-done] [--deploy-reviewed] [--l2-approved]
```

先探测物联网服务器，内容包括：huahai-iot-admin 的工作目录、RELEASE-SHA、10 个单元是否在同一个 release 上、11 个 drop-in 目录里排序最后的文件、可选单元装没装、当前 api.env。然后核对 git，列出“线上..HEAD”的改动并按下表分类：

| 改动 | 处理 |
|---|---|
| `src/`、`scripts/` | 需要 `backend` |
| `src/huahai_iot_admin/data/` | 同时算后端和网页（大屏把资料打进网页包） |
| `admin-web/` | 需要 `web`（有后端改动时先上后端，再上网页，见 §15.3） |
| `sql/` | 先人工执行迁移，再加 `--migrations-applied` |
| `deploy/` 下 nginx 相关 | 先人工改两层 nginx，再加 `--nginx-done` |
| `deploy/` 下其他（单元、env 示例） | 人工核对线上单元文件和 env，再加 `--deploy-reviewed` |
| `pyproject.toml`、`uv.lock` | 拒绝 |
| `scripts/ci/`、`scripts/release/`、`scripts/dev/`、`docs/`、`tests/` 等 | 忽略。工具目录也不打进安装包 |

**L2 闸门**：脚本按路径导入 `scripts/ci/scope.py`，用和 CI 同一套规则判断“线上..HEAD”：`l2_hit(路径)`，加上 `l2_content_hit`（对 `git diff -U0 <线上>..HEAD` 的**新增和删除行**查鉴权特征，规则见 `release-tiers.md`）。只要有命中，就列出这些文件（按内容命中的标“改动行含鉴权特征”），并要求加 `--l2-approved` 才能继续；什么时候可以加，见 `release-tiers.md` 第一节。如果这个文件不存在或导入失败，按**全部改动都是 L2** 处理，并给出提示。

### `backend`

```bash
python3 scripts/release/deploy.py backend --name <短名>          # dry-run：只读探测 + 本机打包 + 打印远程脚本
python3 scripts/release/deploy.py backend --name <短名> --yes    # 真正执行
```

先自动跑一遍 `check`，然后：

1. 本机用 `git archive` 打精简包：包含 `deploy pyproject.toml README.md scripts sql src uv.lock`，排除上面三个工具目录。算 sha256，用完删掉临时目录。
2. 在物联网服务器上建上传目录和备份目录（任一已存在就停），再经两跳 ssh 的 stdin 上传成 `.part` 文件。
3. 在物联网服务器上脱离会话执行主脚本，按顺序：
   - 核对线上和探测时一致：工作目录、SHA、每个 drop-in 目录里排序最后的文件。
   - `.part` 改名，校验 sha256。
   - 解包到 release 目录：属主 root，不能有 `__pycache__` 和 `._*`。写 `RELEASE-SHA.txt`。
   - `uv.lock`、`pyproject.toml` 必须和线上逐字节相同。
   - 写新 api.env。线上 api.env 里除 PYTHONPATH 外还有别的键就停。
   - 用共用 venv 加 `-B` 做导入预检。
   - 备份：drop-in 清单、`/etc/systemd/system/huahai-*` 打包、单元状态、NRestarts、契约、当前已失败单元的基线、`release-before.txt`。
   - 写 11 个新 drop-in（可选单元每装一个多一个），每个都**先把路径记进 `dropins-<短名>.txt`，再写文件**。每个都必须是所在目录里排序最后的。
   - `daemon-reload`，核对 10 个单元的 `DropInPaths` 最后一项是新文件、`WorkingDirectory` 是新目录。
   - 重启 10 个单元（模板 `@` 不重启），可选单元只 `try-restart --no-block`，然后做下面的检查（可选单元不在检查里，状态只写进摘要）。
4. 切换后检查（取自 runbook B3.3 / B7）：
   - 10 个单元都 active；NRestarts 以“刚重启完”时的值为基准，之后不能再涨。
   - 进程 cwd 是新目录，PYTHONPATH 含新目录的 `src`。
   - `healthz` 返回 200。
   - **这 10 个单元**从重启时刻起的 journal 里，没有 `CONTRACT_REQUIRED|MIGRATION_REQUIRED|Traceback|KNOWLEDGE_UNAVAILABLE`。
   - 与切换前的基线相比，`systemctl --failed` **没有新增**失败的 huahai 单元。
   - evaluate 进程只有 1 个；`huahai-history-indexer` 是 active；契约前后一致。
   - 等 30 秒后，再复查一遍单元、healthz、journal。
5. 本机根据远程标记（`DROPINS_WRITTEN` / `SWITCHED` / `ROLLBACK` / `RESULT`）打印一段能直接贴进部署记录的摘要。需要人工处理时，摘要会明确写出来并给出命令。

### `web`

```bash
python3 scripts/release/deploy.py web --name <短名> [--yes]
```

先自动跑 `check`；还有后端改动没上线时拒绝。加 `--yes` 时按顺序：

1. 本机构建：`npm ci` → `npm run build:api`，要求构建后工作区仍然干净、产物里没有 `._*`。
2. 边缘备份 `index.html`、文件清单和旧入口。
3. 增量上传：`COPYFILE_DISABLE=1 rsync -rltv --no-perms --chmod=Du=rwx,Dgo=rx,Fu=rw,Fgo=r --omit-dir-times --ignore-existing --exclude /index.html --exclude '._*'`（目录 755、文件 644）。`--chmod` 必须用符号写法：数字写法 `D755,F644` 要 rsync 3.1+，本机 macOS 自带的 rsync 2.6.9 会报 Invalid argument。本机 rsync 2.6.9 支持这几个选项；如果换成 openrsync，要先确认它也支持。
4. 单独上传 `index.html.new`。
5. 边缘在服务器上脱离会话执行换入口，换之前先核对：
   - index.html 在备份之后没被改过；
   - 文件属主已改回 root；
   - 目录里没有 `._*`；
   - 新 index 引用的 `assets/*` 都在；
   - 新 index 的入口名等于本机构建的入口名。
   核对都通过后，原子替换 `index.html`，并把新入口写进 `web-entry-new.txt`。
6. 本机从公网取 `https://iot-admin.huahainongke.com/`，确认入口 js 等于新构建且返回 200。不符就自动执行网页回滚。

### `rollback`

```bash
python3 scripts/release/deploy.py rollback backend --name <短名> [--date YYYYMMDD] [--yes]
python3 scripts/release/deploy.py rollback web     --name <短名> [--date YYYYMMDD] [--yes]
```

同样默认 dry-run，执行时也是在服务器上脱离会话。

- **后端**：先看线上当前的 WorkingDirectory：
  - **等于这次发布的新 release**：正常回滚，步骤见下。
  - **等于旧 release、清单里的 drop-in 都已不存在，且备份目录里有 `rollback-failed` 标记**：说明之前的回滚已经删掉 drop-in 并 `daemon-reload`，只是重启后核对没通过。这时只重启 10 个单元并重新核对（重试）。
  - **等于旧 release、drop-in 都已不存在、但没有 `rollback-failed` 标记**（发布在重启前就失败并已清理，或已回滚成功）：无需回滚，直接退出，不重启任何单元。
  - 其他情况一律拒绝（之后又发过版，或者状态对不上）。

  正常回滚：
  - 按 `dropins-<短名>.txt` 删除本次新 drop-in，只删 `/etc/systemd/system/huahai-*.service.d/*.conf` 下的；
  - `daemon-reload`，重启 10 个单元；可选单元：旧 release 里有它的代码就 `try-restart --no-block`，没有就 `stop`；
  - 核对全部回到 `release-before.txt` 里的旧目录，healthz 返回 200。

  上一版的 drop-in 一直保留着，所以删掉新的就回到了旧版。
- **网页**：先确认线上入口**仍等于这次换上的入口**（`web-entry-new.txt`），不是的话拒绝。然后放回备份的 `web-index.before.html`（旧的带 hash 资源都还在），再从公网核对入口回到旧值。

### `status`（只读）

```bash
python3 scripts/release/deploy.py status backend|web --name <短名> [--date YYYYMMDD]
```

先显示线上现状：后端是 huahai-iot-admin 当前的工作目录；网页是当前入口，并说明它等于这次换上的入口（`web-entry-new.txt`）、等于发布前的入口，还是都不是。然后按运行名末尾的时间戳排序，列出每次运行的退出码、标记行和日志最后 30 行，并给出中文结论：

- 远程进程还活着就写“仍在执行”；
- 网页换入口成功写“服务器已换入口（公网核对见当次输出）”，因为公网核对是在本机做的，status 看不到。

ssh 失败时报错并返回非 0。本机中断后，用它确认远程最终结果。

## 失败时自动做了什么

| 失败位置 | 自动处理 |
|---|---|
| 检查 / 打包 / 建目录 / 上传 / 解包 / 预检 / 备份 | 直接停，线上没变（只多了新目录或备份文件） |
| 写 drop-in 后、重启前 | 按清单删除已写的新 drop-in，`daemon-reload`。服务没有重启 |
| 重启后任何检查不通过 | 删除新 drop-in → `daemon-reload` → 重启 10 个单元 → 核对回到旧目录 |
| 网页：换 `index.html` 之前 | 删除 `index.html.new`，线上入口没变（新增的带 hash 文件留着无害） |
| 网页：换入口后，边缘核对或公网核对不通过 | 放回备份的 `index.html` |
| 本机中断 / 断网 | 服务器上照常执行完，包括失败时的回滚。本机摘要写“结果未知”，用 `status` 查看 |

自动回滚核对失败时（`ROLLBACK=FAILED`），情况和一般失败不同：本次的新 drop-in **已经删掉**并 `daemon-reload` 过，线上单元配置已经指回旧目录，没通过的是重启后的核对（单元没起来、cwd 不对或 healthz 不是 200）。这时**不要**再按清单删文件。摘要会写“**需人工处理**”，并给出另一套提示：

1. 用 `status`、`systemctl status <10 个单元>`、`journalctl -u huahai-iot-admin -n 100` 查原因；
2. 原因排除后，执行 `rollback backend --yes`，这时它只做“重启 + 核对”；
3. 或者手动 `systemctl restart` 10 个单元，对照 `units-before.txt` 核对 cwd，再用 curl 检查 healthz。

网页放回失败时，摘要同样写“需人工处理”，并给出下一节的边缘命令。

## 手动回滚（脚本不可用时）

物联网 root shell（`V=/var/backups/huahai-release-<tag>`）：

```bash
systemctl show -p WorkingDirectory --value huahai-iot-admin   # 先确认线上仍是这次的新 release
xargs rm -v < "$V/dropins-<短名>.txt"
systemctl daemon-reload
systemctl restart huahai-iot-admin
systemctl restart huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather \
                  huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis
systemctl try-restart --no-block huahai-farm-koi-scoring   # 可选单元；旧 release 没有 src/huahai_iot_farm/koi_score_worker.py 时改为 systemctl stop
systemctl try-restart --no-block huahai-farm-kb-recognition   # 可选单元；旧 release 没有 src/huahai_iot_farm/kb_recognition_worker.py 时改为 systemctl stop
systemctl try-restart --no-block huahai-farm-ai-reports   # 可选单元；旧 release 没有 src/huahai_iot_farm/ai_report_worker.py 时改为 systemctl stop
systemctl try-restart --no-block huahai-billing   # 可选单元；旧 release 没有 src/huahai_billing/app.py 时改为 systemctl stop
systemctl try-restart --no-block huahai-camera-intake   # 可选单元；旧 release 没有 src/huahai_iot_farm/camera_intake_app.py 时改为 systemctl stop
systemctl try-restart --no-block huahai-farm-camera-routine   # 可选单元；旧 release 没有 src/huahai_iot_farm/camera_routine.py 时改为 systemctl stop
systemctl try-restart --no-block huahai-stock-recognition   # 可选单元；旧 release 没有 src/huahai_iot_farm/stock_document_worker.py 时改为 systemctl stop
systemctl try-restart --no-block huahai-farm-camera-ai   # 可选单元；旧 release 没有 src/huahai_iot_farm/camera_ai_worker.py 时改为 systemctl stop
cat "$V/units-before.txt"   # 对照：cwd 应回到这里的旧目录
```

边缘 root shell：

```bash
grep -o 'assets/index-[^"]*\.js' /var/www/huahai-iot-admin/dist/api/index.html; cat /var/backups/huahai-release-<tag>/web-entry-new.txt   # 两者应相同
cp /var/backups/huahai-release-<tag>/web-index.before.html /var/www/huahai-iot-admin/dist/api/index.html
chown root:root /var/www/huahai-iot-admin/dist/api/index.html; chmod 644 /var/www/huahai-iot-admin/dist/api/index.html
```

整套 systemd 目录还可以对照 `$V/systemd-before.tgz` 恢复。回滚后 release 目录和上传目录留着，不删。如果锁文件被异常进程占着，先用 `fuser /run/lock/huahai-release.lock` 看是谁占着，确认没有发布在跑之后再处理。

## drop-in 文件名到上限

每发布一次，文件名就多一个 z；文件名上限是 255 字节，超过时脚本会拒绝。huahai-iot-admin 目前约 140 个 z，按每次多一个算，大约还能发 90 次。快到上限时，在维护窗口里人工整理，按顺序：

1. `ls -1 <目录> | LC_ALL=C sort`，分清两类文件：发布类（只含 `WorkingDirectory=` / `EnvironmentFile=`）和非发布类（例如 water-analysis 那份带 `[Unit] Description=`）。非发布类一律保留。
2. 新建一个短名文件，例如 `zz-current.conf`，内容和当前生效的最后一个发布 drop-in 相同；它必须排在所有非发布类 drop-in 之后。
3. 删除全部旧的发布类 drop-in，然后 `daemon-reload`。
4. 核对每个单元的 `systemctl show -p DropInPaths,WorkingDirectory`：工作目录必须没变。不需要重启。
5. 在部署记录里写明。下次发布脚本会从 `zz-` 继续加 z。

注意：整理之后，旧备份里的 drop-in 清单就不能再用来回滚了。

## 可选单元（`OPTIONAL_UNITS`）

`huahai-mqtt-provision`、`huahai-mqtt-expiry` 和三个盒子服务（`huahai-gateway-onboarding`、`huahai-config-dispatch`、`huahai-config-download`）不归这个脚本切，要手工换，见 `docs/DEPLOYMENT.md` 22.3、26.5。

`deploy.py` 里除了 10 个必选单元（`UNITS`），还有可选单元，目前有 `huahai-farm-koi-scoring`（锦鲤品相评分，`docs/DEPLOYMENT.md` 第 17 节）、`huahai-farm-kb-recognition`（知识库拍照 AI 识别，`docs/DEPLOYMENT.md` 对应章节）、`huahai-farm-ai-reports`（承保基地 AI 分析报告，`docs/DEPLOYMENT.md` 16.10）、`huahai-billing`（AI 用量计量，第 20 章）、`huahai-camera-intake` 和 `huahai-farm-camera-routine`（果园摄像头收图和例行任务，第 25 章）、`huahai-stock-recognition`（进出库拍单识别，第 34 章）、`huahai-farm-camera-ai`（果园摄像头 AI 看照片，第 35 章）。可选单元**从不作为发布或回滚的闸门**：

- 探测时用 `systemctl cat` 看它装没装。没装，或 drop-in 目录里还没有发布类 drop-in：当它不存在，照常发布，`check` 照常通过。
- 装了且有 drop-in：和别的单元一样写新 drop-in、记进清单、回滚时一起删（drop-in 个数按实际清单算）。
- 不进 `restart_all`、单元核对、NRestarts、journal 检查和 failed 单元检查。切换后、回滚后只 `systemctl try-restart --no-block`：在跑就重启，停着就不动，
  所以 `systemctl disable --now` 是跨发布一直有效的停用开关。回滚目标 release 里没有它的代码文件（`OPTIONAL_UNIT_CODE`）时改为 `systemctl stop`。
- 摘要里多一行“可选单元 …：active / inactive / failed / not-installed（只报告，不作为闸门）”。

第一次装可选单元（单元文件、环境文件、第一份 drop-in = 复制 huahai-iot-admin 目录里排序最后的那份）和第一次启动都是人工做的，见各自的部署说明。

## 为什么迁移和 nginx 仍然手动

- **数据库迁移**：每次的迁移顺序、前置只读核对、回退 SQL 都不一样（见 `docs/DEPLOYMENT.md` 第 10.x、15.2、16 节各自的“顺序 / 回退”）。有的迁移不能回退，必须先做全库备份（第 11 节备份、第 12 节恢复演练）。所以脚本不执行 SQL，只在 `sql/` 有变化时要求加 `--migrations-applied`，表示人已经按文档做完。迁移一般在换代码之前做。
- **nginx**：白名单分边缘（宝塔 nginx）和中继两层，要插在指定 map 的指定行后面，两层都 `nginx -t` 通过后才 reload（例：runbook B4、`docs/DEPLOYMENT.md` §15.3 第 3 条、§16.3）。插在哪里由人看现场判断更稳。先加白名单是无害的（旧代码对新路径返回 404），所以可以先做 nginx，再跑 `backend`。
- **依赖 / 单元文件**：共用 venv 和单元文件的改动会影响所有 release，脚本一律拒绝，或者要求人工确认。
- 数据库、TDengine 的备份、恢复与升级见 `docs/DEPLOYMENT.md` 第 11–13 节；发布顺序见 §15.3 第 6 条（后端 → nginx → 网页 → 小程序）。

## 测试

```bash
python3 -m pytest scripts/release/test_deploy.py -q
# 或：python3 -m unittest discover -s scripts/release -p 'test_*.py'
```

测试只覆盖纯函数，不连任何服务器：

- drop-in 文件名（含 255 字节上限）；
- 改动分类（工具目录、共用资料）；
- 闸门：干净、origin/main、祖先、各个标志、L2（含直接加载仓库真实 `scripts/ci/scope.py`、按删除行命中）；
- 回滚核对失败后的提示与重试分支；status 的分段与结论；
- 发布结果判断；
- 生成的远程脚本含锁、先记清单再写文件、关键步骤和回滚，且能通过 `bash -n`；
- 脱离会话的启动器；
- 两跳 ssh 命令没有嵌套引号。
