# 2026-11-29 合并发布清单：保险公司查看授权（070–077）+ 资质与检测资料分类（062）

**状态：未发布。下面每一个改动生产的动作都要用户单独点头（见第 0 节）。**

本清单把下面几份合成一份，按本清单执行；几份来源说法不一致时，以本清单为准：

- `docs/DEPLOYMENT.md` §16（16.1–16.9，保险公司第 1–5 期）及其引用的 §10.7.4(d)；
- `docs/plans/LAB_DOCUMENT_CATEGORY_RELEASE_20261129.md`（资料分类）；
- `.superpowers/sdd/RELEASE_20261129_INSURER/` 下的 `platform-merge-report.md`、`merge-review-report.md`、`rehearsal-report.md`、`miniapp-merge-report.md`、`category-display-platform-report.md`、`category-display-miniapp-report.md`、`server-inspection-report.md`（生产服务器只读核查，服务器时间 2026-11-30 11:06–11:20，第 11 节的占位按它填）。

| 部分 | 来源 |
|---|---|
| 后端 + 迁移 + 网页 | 平台分支 `claude/release-20261129-insurer`：线上 `a667005` → `76ad89b`（并入资料分类 062）→ `8364846`（并入保险第 1–5 期 070–077）→ `1e9d748`（保险只看塘级资料）→ `32570c5`（本清单初版）→ `eb66078`（保险大屏资料每条标分类名）→ 当前 HEAD `069c89f`（删除测试保险公司的运维脚本 `sql/ops/delete_insurer_test_data.sql` + 复制库用例），再加本清单这一次文档提交。打包以 1.3 时 `git rev-parse HEAD` 为准。`1e9d748` 之后没有动 `sql/baseline/`，迁移文件与演练时相同 |
| 小程序 | 小程序分支 `claude/mini-release-20261129-insurer` @ `fe2b59b`（含线上开发版 `0a99192`（0.6.4-rc.20261129）+ 保险分包 + 资料分类 + `fe2b59b` 保险塘详情资料按分类分组显示） |
| release 目录 | `/opt/huahai-iot-releases/farm-20261129-insurer/platform`（上一版：`/opt/huahai-iot-releases/farm-20261129-screen/platform`，后端 `a667005`） |
| 安装包与 api.env | `/data/import/farm-20261107/release-20261129-insurer/`（`release-slim.tgz`、分片 `parts/`、`api.env`；上一版 `/data/import/farm-20261107/release-20261129-screen/`） |
| systemd drop-in 后缀 | `-insurer-20261129.conf`（上一版 `-screen-20261129.conf`）；每个单元的文件名在各自上一版基础上多一个 z，见 4.2 |
| 备份目录 | 库：IoT `/data/backups/huahai-release-20261129-insurer/`；单元 / nginx / 网页“换之前”副本：IoT 和边缘各一份 `/var/backups/huahai-release-20261129-insurer/`（目录 700、文件 600） |

**写法约定**：

- 机器：**边缘 / 外网** `8.163.16.32`（官网、后台网页静态文件、宝塔 nginx 的 edge 层）；**IoT / 内网** `172.17.228.115`（数据库容器、systemd 单元、nginx relay 层、后台 nginx 的 IoT 层）。下文每段开头写明在哪台。
- 登录：本机 `ssh -i ~/.ssh/aimaimai_deploy -o IdentitiesOnly=yes -o BatchMode=yes root@8.163.16.32`（直接 root）；在边缘上 `ssh -i /etc/huahai-ops-ssh/id_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes huahai-ops@172.17.228.115`，再 `sudo -n` 拿 root。本机一条命令的写法同 `fetch_backup.py` 的 OUTER + INNER（外层 ssh 里套内层 ssh）。
- **数据库在容器 `huahai-iot-postgres-1` 里**（postgres:16.15，库 `huahai_iot`，`huahai_owner` 是 SUPERUSER）。宿主机上不直接跑 `psql -d huahai_iot`，也不能用 `psql -f 相对路径`（文件在宿主机、psql 在容器里）。做法是：**SQL 文件先放在 IoT 宿主机上（本次就是新 release 目录里的 `sql/…`），再用 `<` 从宿主机喂给容器里 psql 的标准输入**，即 `docker exec -i huahai-iot-postgres-1 psql -U huahai_owner -d huahai_iot -v ON_ERROR_STOP=1 < 文件`。核查时实测可用的完整写法（密码从容器的 `POSTGRES_PASSWORD_FILE` 读）封装成下面的函数，下文都用它们。
- 在 IoT 机 root shell 里先定义：

```bash
R=/opt/huahai-iot-releases/farm-20261129-insurer/platform
# 容器里以 huahai_owner 连 huahai_iot；等价于 docker exec -i huahai-iot-postgres-1 psql -U huahai_owner -v ON_ERROR_STOP=1 …
PG() { docker exec -i -e PGOPTIONS="${PGOPTS:-}" huahai-iot-postgres-1 sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec psql -X -U huahai_owner -d huahai_iot -v ON_ERROR_STOP=1 "$@"' psql "$@"; }
q()        { PG -Atc "$1"; }
contract() { q "SELECT farm._history_contract_ok(), farm._history_contract_hash()"; }
up()       { PGOPTS='-c lock_timeout=5s' PG < "$R/sql/baseline/next/$1.sql"; }
down()     { PGOPTS='-c lock_timeout=5s' PG < "$R/sql/baseline/next/rollback/$1_down.sql"; }
q "SELECT current_user, current_database()"      # 期望 huahai_owner|huahai_iot
# 契约正常值：t|39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1
```

- 迁移文件里没有 `\i` / `\ir` 之类引用别的文件的命令，用标准输入喂入不受影响。
- **服务器时间已是 11-30**（本机文档日期 11-29），部署记录里的时间一律按服务器时间写。
- 仍需用户提供 / 确认的标【需用户提供 / 确认 #n】，第 11 节汇总。

---

## 0. 需要用户逐项授权的动作

一项一问，前一项做完、核对通过后再问下一项。不能把几项合成一次授权。

| # | 动作 | 对应章节 |
|---|---|---|
| A1 | 把新代码上传到服务器 release 目录、写新 `api.env`（只放文件，不启用） | 1.3 |
| A2 | 生产数据库备份 | 2 |
| A3 | 在生产执行迁移 062 → 070 → … → 077 | 3 |
| A4 | 换后端代码：API 与全部 farm worker（10 个单元）切到新 release 并重启 | 4 |
| A5 | nginx 放行：农事 edge + relay 两层、后台 edge + IoT 两台；农事两层通用块放行 DELETE（用户 2026-11-29 已同意放行 DELETE，执行时仍按本项单独点头） | 5 |
| A6 | 网页：admin-web 增量上传（打包排除 `._*`），最后换 `index.html`；换完后清理静态目录里已有的 168 个 `._*` 文件（先整目录备份到 /var/backups/huahai-release-20261129-insurer/，执行人 2026-11-29 定） | 6 |
| A7 | 小程序：上传开发版（版本号 `0.6.5-rc.20261130`，用户 2026-11-29 交执行人定） | 7 |
| A8 | 小程序：设为体验版 | 7 |
| A9 | 小程序：提交审核（本次不做：用户 2026-11-29 说目前没有线上版、全部是体验版） | 7 |
| A10 | 小程序：审核通过后发布（本次不做，同上） | 7 |
| A11 | 上线后走查：在生产建测试保险公司、加测试人员、授权、建大屏幕账号、让演练塘真出一次预警 | 8 |
| A12 | 删除走查用的测试保险公司（先在后台停用，再执行 `sql/ops/delete_insurer_test_data.sql`；用户 2026-11-29 已定“用完删掉”，执行时仍单独点头） | 8.9 |
| R | 任何一步的回退（070 回退会删掉全部保险公司数据，单独再确认一次） | 9 |

---

## 1. 上线前

### 1.1 本机已完成的证据（不用再做，上线当天对照）

- **合并审查**（`merge-review-report.md`）：Critical 0 / Important 2 / Minor 6，结论“可以进入演练”。
  - 三边没有语义冲突，`a667005` 的大屏改动（`CommandScreen.tsx`、`aeration_advice.py`、`screen_ponds.py`、`huahai-farm-water-analysis.service.example` 等）在 HEAD 里与 `a667005` 完全相同。
  - I-1（统一清单、遗漏的前置条件）：由本清单补上——077 执行者角色与 §10.7.4(d)（3.10）、回退 077 前导出大屏幕账号名单 CSV（9.5）、077 之后不能单独重跑 070 / 072 / 074（3.11）、062 空窗期（7.4）。
  - I-2（整基地授权时基地级资料也不给）：用户 2026-11-29 已定，按“只看直接挂在这口塘上的资料，公司级、基地级的看不到”执行，整基地授权也一样（见 8.3）。
- **生产备份演练 PASS**（`rehearsal-report.md`，演练库 55859，2026-11-29 生产备份）：
  - 062 + 070–077 两轮上线、一轮整体回退全部 rc=0；单个文件 0.12–0.42 秒，整轮上线约 1.7 秒，整体回退约 1.6 秒（本机、无业务进程连库；生产有在线进程会有锁等待，会慢一些）。
  - 契约始终 `t`、哈希 `39d7a31c…f8b1` 不变；072 与 073 之间短暂为 `f`（预期）；073 后 `can_read_unit` 指纹 `8bc099a9557a88b46fb7f6e8a30b999c`。
  - 生产 3 条资料迁移后全部是 `LAB_REPORT / UNIT`，归属指纹不变；现有公司、基地、塘、人员、成员、会话、电脑账号等计数和整表 md5 前后相同。
  - 整体回退后结构与回退前逐字相同（0 行差）。
  - 077 前角色核对两轮都是 `t`（演练库与生产角色导出里 `huahai_owner` 都是 SUPERUSER + BYPASSRLS）。
  - 迁移文件 sha256 前 12 位（上线当天在服务器上复核，见 1.3 第 4 条）：
    062 `16bf9130b0ad`、070 `f9a1ff6e8078`、071 `592a8924f538`、072 `77319f59dd2c`、073 `04bb336aeaab`、074 `49da5bbb66b6`、075 `a766c01f25a3`、076 `d8532338bb33`、077 `8381eed50daf`；
    回退 062 `e436fcf2e5d3`、070 `fbdb6bc5fbec`、071 `ba909394c212`、072 `1f8fc0b19fdd`、073 `6574b3c0f259`、074 `dff5233ff3e4`、075 `a8774f01393d`、076 `08be81a6617a`、077 `9ba80a6fee73`。
  - **演练没覆盖的**：生产备份里没有保险公司数据，075 / 077 回退里“停用账号 + 行级安全自检”只在 0 行时跑过；`runtime_task_scopes('notifications')` 前后都是 0 行，检验偏弱；**养殖公司成员扫码登录仍成功没实测**（075 改了扫码三个函数，放到 8.4 上线后核对）；没验证非超级用户执行路径。
- **测试对照基线 `a667005`**（`platform-merge-report.md` 第 5 节、`miniapp-merge-report.md` 第 3 节）：
  - 后端：基线 136 条失败 → 合并后 138 条，基线的 136 条都在，多出的 2 条原因见 10.1，都不是代码问题。
  - admin-web：`npm run typecheck` 通过；`npm test` 基线和合并后都是同样 8 条失败。
  - 小程序：`npm run check` PASS；`node --test ../tests/*.test.cjs` 391 条全过；`npm test` 61 条失败与基线相同。
- **初版清单之后加的两组提交**（`category-display-*-report.md`）：
  - 平台 `eb66078`（保险大屏资料每条标分类名）：`npm run typecheck` 通过；vitest 全量新用例通过，失败仍是基线那 8 条。`069c89f`（删除测试保险公司脚本）：复制库用例连续两次通过。
  - 小程序 `fe2b59b`（保险塘详情资料按分类分组）：`npm run check` PASS；`*.test.cjs` 394/394；`*.test.js` 61 条失败与基线相同。

### 1.2 上线当天要核对的（只读，结果写进部署记录）

服务器核查（11-30 11:06–11:20）时下面各条都已满足；上线当天再跑一次，确认核查之后没人动过。

1. **IoT 机：后端确实还是 `a667005`，此后没人发过版**：

   ```bash
   cat /opt/huahai-iot-releases/farm-20261129-screen/platform/RELEASE-SHA.txt   # 期望 a667005
   ls -lt /opt/huahai-iot-releases/ | head                                       # 最新的应是 farm-20261129-screen
   UNITS="huahai-iot-admin huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis"
   for u in $UNITS; do pid=$(systemctl show -p MainPID --value "$u"); \
     echo "$u $(systemctl is-active $u) restarts=$(systemctl show -p NRestarts --value $u) $(readlink /proc/$pid/cwd)"; done
   systemctl list-units --all 'huahai-farm-*@*' --no-legend          # 期望无输出（当前没有任何 @ 实例在跑）
   find /etc/systemd/system /etc/nginx /etc/huahai-iot-admin -newermt '2026-11-29 13:00' | head   # 期望无输出
   ls -d /opt/huahai-iot-releases/*insurer* /data/import/farm-20261107/*insurer* 2>/dev/null      # 期望无输出
   ```

   判据：SHA 是 `a667005`；没有比 `farm-20261129-screen` 更新的 release 目录；上面 10 个单元都 `active`、`restarts=0`、cwd 是 `/opt/huahai-iot-releases/farm-20261129-screen/platform`；`find` 没有输出。
   **不满足就停**：有人在 `a667005` 之后发过版，要先把那个提交合进本分支、重跑测试和审查，再回来。
   把循环输出原样存进 `$V/units-before.txt`（第 2 节）和部署记录，下文叫“单元清单”。

   核查时的单元现状（供对照）：

   | 单元 | 当前 drop-in 个数 | 说明 |
   |---|---|---|
   | `huahai-iot-admin.service` | 46 | uvicorn `huahai_iot_admin.production:create_production_admin_app` 127.0.0.1:8081 |
   | `huahai-farm-evaluate.service` | 14 | runtime_tasks --task evaluate |
   | `huahai-farm-notifications.service` | 14 | runtime_tasks --task notifications |
   | `huahai-farm-quality-reports.service` | 14 | runtime_tasks --task quality-reports |
   | `huahai-farm-lab-documents.service` | 12 | runtime_tasks --task lab-documents |
   | `huahai-farm-weather.service` | 12 | runtime_tasks --task weather |
   | `huahai-farm-pond-map.service` | 13 | runtime_tasks --task pond-map |
   | `huahai-farm-koi-routine.service` | 3 | runtime_tasks --task koi-routine |
   | `huahai-farm-market-export.service` | 2 | `huahai_iot_farm.market_export`；单元文件本身仍写 `farm-20261128-market`，被 `zz-screen-20261129.conf` 覆盖到 screen |
   | `huahai-farm-water-analysis.service` | 1 | `huahai_iot_farm.water_analysis` |

   全部 python 都是 `/opt/huahai-iot-releases/farm-20261107/.venv`（Python 3.12.14）。模板 `huahai-farm-lab-documents@` / `quality-reports@` / `weather@` 都 disabled、没有运行中的实例；上一版只给 `huahai-farm-quality-reports@.service.d/` 放了 drop-in。
   不在 screen 上、本次不动的：`farm-20261107` 上的 channel-worker、farm-source、mqtt-ingest、lab-egress（PYTHONPATH 指 `farm-20261107-net1`）、history-indexer（`/opt/huahai-history-indexer-20261108/`）；`/opt/huahai-iot-platform` 上的 huahai-iot、tcp-pilot（这两个 NRestarts=1 是既有值）、config-dispatch、config-download、document-worker、gateway-onboarding、iot-read-proxy、screen-auto-publication；timer 拉起的 koi-demo-feed、mqtt-certificate-check / alert@、mqtt-expiry、mqtt-provision、pond-standards、yongxing-backfill；disabled 的 farm-net1-check / new-check / old-check。
2. **IoT 机：生产库还没有本次的对象**：

   ```bash
   q "SELECT to_regclass('farm.insurers'), to_regclass('iam.insurer_display_accounts'), (SELECT count(*) FROM information_schema.columns WHERE table_schema='farm' AND table_name='lab_documents' AND column_name='category')"
   # 期望 ||0（两个空、一个 0）
   contract                                                                     # 期望 t|39d7a31c…f8b1
   q "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"
   # 期望 fdbf62fee8e95e2250e68515e2652b14
   ```

   不符就停，问清楚是谁执行过什么。（`sql/baseline/next/0xx` 这一套从没写进任何迁移记录表，`iam.schema_migrations` 只记老体系，所以只能靠对象在不在来核对。）
3. **执行者角色**（§10.7.4(d) + §16.9）：

   ```bash
   q "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('huahai_owner','huahai_admin_rpc_owner','huahai_farm_runtime','huahai_admin_login') ORDER BY rolname"
   # huahai_owner 那行：rolsuper 或 rolbypassrls 至少一个是 t（核查时 rolsuper=t）
   q "SELECT r.rolsuper OR (pg_has_role(current_user,'huahai_admin_data_rpc_owner','MEMBER') AND pg_has_role(current_user,'huahai_admin_rpc_owner','MEMBER')) FROM pg_roles r WHERE r.rolname = current_user"
   # 必须是 t
   ```

   不是 `t`：077 会整体回滚（安全，但上线卡住）；077 回退的自检也会拒绝。先停，问用户换执行者。
4. **磁盘空间**：

   ```bash
   df -h /data / ; q "SELECT pg_size_pretty(pg_database_size('huahai_iot'))"
   ```

   核查时 IoT `/data` 98G 可用 62G、`/` 40G 可用 23G；一份 `-Fc` 全库备份约 0.87 GB。判据：`/data` 剩余远大于 2 倍库大小、`/opt` 放得下一份 release（上一版 21M）。边缘 `/` 99G 已用 78G、可用 17G（83%），网页备份放得下，但偏满，留意。不够就停。
5. **备份位置**：库 `/data/backups/huahai-release-20261129-insurer/`（命名沿用 `/data/backups/huahai-release-20261128/`）；换之前的副本 IoT 和边缘各 `/var/backups/huahai-release-20261129-insurer/`（沿用 `/var/backups/huahai-screen-20261129/` 的位置）。
6. **线上小程序当前版本号**：开发版按部署记录是 `0.6.4-rc.20261129`（`0a99192`），**需用户在 mp.weixin.qq.com“版本管理”确认**开发版仍是它；体验版、线上版各是哪个号【需用户提供 / 确认 #11】。用来定 7.2 的版本号。

### 1.3 打包并上传 release 目录（授权 A1，不启用）

照上一版 `farm-20261129-screen` 的做法：release 目录里只放代码（slim：`deploy/ pyproject.toml README.md scripts/ sql/ src/ uv.lock` + `RELEASE-SHA.txt`），root 属主、文件 644 / 目录 755，不放 `.git`、`.venv`、`__pycache__`、env 文件；安装包和 `api.env` 放 `/data/import/farm-20261107/release-20261129-insurer/`；venv 共用 `/opt/huahai-iot-releases/farm-20261107/.venv`（`uv.lock` / `pyproject.toml` 与 `a667005` 相同，不新建 venv）。

1. 本机：

   ```bash
   cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-release-20261129-insurer
   git status --short            # 必须为空
   git rev-parse HEAD            # 记下，下文叫 <REL_SHA>
   git diff --quiet a667005 HEAD -- uv.lock pyproject.toml && echo venv-same   # 期望 venv-same
   git archive --format=tar.gz -o /tmp/release-slim.tgz HEAD deploy pyproject.toml README.md scripts sql src uv.lock
   shasum -a 256 /tmp/release-slim.tgz        # 记进部署记录
   ```

   （`git archive` 不会带 macOS `._*` 文件；包大时照以往分片放 `parts/` 再在服务器上拼回。）
2. IoT 机（A1）：

   ```bash
   I=/data/import/farm-20261107/release-20261129-insurer
   install -d -m 755 "$I" && install -d -m 755 "$R"
   # 把 release-slim.tgz 传到 "$I/"，sha256sum 与本机一致
   tar -xzf "$I/release-slim.tgz" -C "$R" && echo '<REL_SHA>' > "$R/RELEASE-SHA.txt"
   chown -R root:root "$R"; find "$R" -type d -exec chmod 755 {} +; find "$R" -type f -exec chmod 644 {} +
   # 新 api.env：照上一版只有一个 PYTHONPATH= 键，换 release 目录名
   sed 's#/farm-20261129-screen/#/farm-20261129-insurer/#g' /data/import/farm-20261107/release-20261129-screen/api.env > "$I/api.env"
   chown root:root "$I/api.env"; chmod 644 "$I/api.env"
   diff /data/import/farm-20261107/release-20261129-screen/api.env "$I/api.env"   # 只应 release 目录名不同
   grep -c 20261129-screen "$I/api.env"                                          # 期望 0
   ```

3. 判据：

   ```bash
   cat "$R/RELEASE-SHA.txt"
   ls "$R"                                    # deploy pyproject.toml README.md RELEASE-SHA.txt scripts sql src uv.lock
   find "$R" ! -user root | wc -l             # 0
   find "$R" -name '__pycache__' -o -name '._*' | wc -l   # 0
   ```

4. 迁移文件复核：

   ```bash
   cd "$R" && sha256sum sql/baseline/next/062*.sql sql/baseline/next/07[0-7]*.sql sql/baseline/next/rollback/062*.sql sql/baseline/next/rollback/07[0-7]*.sql | cut -c1-12
   ls sql/ops/delete_insurer_test_data.sql    # 8.9 要用
   ```

   18 个前缀与 1.1 列的完全一致。不一致就停（说明上传的不是演练过的那份）。
5. （可选，照上一版）预检：用 `systemd-run` 以服务同身份、同环境文件 + 新 `api.env`、新工作目录跑一遍——admin 打出 `ADMIN_APP_BUILD_OK`，9 个 worker 不带 `--execute` 检查模式 rc=0。**注意 062 / 075 没执行前新代码的启动检查会失败（3.12）**，所以预检要放到第 3 节迁移之后、第 4 节切换之前做；日志放 `$V/preflight-*.log`。

---

## 2. 备份（授权 A2）

IoT 机：

```bash
B=/data/backups/huahai-release-20261129-insurer
V=/var/backups/huahai-release-20261129-insurer
umask 077; install -d -m 700 "$B" "$V"
docker exec huahai-iot-postgres-1 sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec pg_dump -Fc -U huahai_owner -d huahai_iot' > "$B/database.dump"; echo $? > "$B/dump.exit"
cat "$B/dump.exit"                                                   # 0
sha256sum "$B/database.dump" > "$B/database.dump.sha256"
docker exec -i huahai-iot-postgres-1 pg_restore -l < "$B/database.dump" | grep -c 'TABLE DATA'          # 大于 0
docker exec -i huahai-iot-postgres-1 pg_restore -l < "$B/database.dump" | grep -E 'lab_documents|invalidate_quality_reports' | head   # 资料分类要求的对象在
```

同时存下“换之前是什么样”，回退要用：

```bash
# IoT 机
find /etc/systemd/system -path '*huahai*' -name '*.conf' | sort > "$V/dropins-before.txt"
tar -czf "$V/systemd-before.tgz" /etc/systemd/system/huahai-*
# 1.2 第 1 条的单元循环输出
for u in $UNITS; do pid=$(systemctl show -p MainPID --value "$u"); echo "$u $(readlink /proc/$pid/cwd)"; done > "$V/units-before.txt"
cp -p /etc/nginx/conf.d/02-huahai-farm-route-map.conf /etc/nginx/conf.d/01-huahai-admin-route-map.conf \
      /etc/nginx/snippets/huahai-farm-relay.locations.conf "$V/"
chmod 600 "$V"/*
```

```bash
# 边缘机
V=/var/backups/huahai-release-20261129-insurer
umask 077; install -d -m 700 "$V"
cp -p /www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf /etc/nginx/snippets/huahai-farm-edge.locations.conf "$V/"
cp -p /var/www/huahai-iot-admin/dist/api/index.html "$V/web-index.before.html"
chmod 600 "$V"/*
```

判据：`dump.exit` 是 0、`database.dump` 非空（约 0.87 GB）、sha256 已写、`pg_restore -l` 能列出内容；IoT 3 份 nginx 副本 + systemd 包、边缘 2 份 nginx 副本 + `web-index.before.html` 都在；目录 700、文件 600（上一版 screen 备份目录是 755 / 644，与惯例不符，本次不要照抄，见 10.7）。失败（磁盘满、权限）就停，不往下走。

---

## 3. 迁移（授权 A3）

IoT 机，先按“写法约定”定义好 `PG / q / contract / up / down`。

**全部迁移都要在换代码之前做完。** 旧代码（`a667005`）在 062、070–077 之后照常工作（各期文档已逐条说明：旧代码不碰新对象；077 已执行而代码是旧的也安全），所以迁移和换代码之间隔一会儿没关系，但不要拖太久。

失败通用处理：

- `lock_timeout` 报错（拿不到锁）：等几秒重跑同一个文件（全部可重复执行），不要跳过。
- 其他报错：停，不要往下执行，也不要换代码；对照 9.6 只回退已执行的那几步（旧代码在跑，回库安全）。

### 3.1 执行前

```bash
contract     # 期望 t|39d7a31c…f8b1，记下
```

### 3.2 062 资料分类

```bash
up 062_lab_document_category && contract
q "SELECT category, scope_level, count(*) FROM farm.lab_documents GROUP BY 1,2"
```

判据：rc=0；契约 `t|39d7a31c…`；只有 `LAB_REPORT|UNIT|<条数>` 一行（演练时生产是 3 条）。

### 3.3 070 保险公司表

```bash
up 070_insurers && contract
```

判据：rc=0、契约不变。重复执行时打印若干 `already exists, skipping` 正常。

### 3.4 071 手机号互斥

```bash
up 071_insurer_phone_exclusive && contract
```

判据：rc=0、契约不变。第一次执行打印 `NOTICE: trigger "guard_insurer_membership" … does not exist, skipping`，正常。

### 3.5 072 + 3.6 073（紧挨着执行，中间不停）

```bash
up 072_insurer_read_access && up 073_history_contract_reapprove_insurer && contract
q "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"
```

- 072 之后、073 之前契约短暂为 `f`，历史索引进程 `huahai-history-indexer.service` 会因 `CONTRACT_MISMATCH` 以退出码 78 自停，**不会自动恢复**（单元有 `RestartPreventExitStatus=78`）——所以两条连着跑，且 **073 之后必须手动 `systemctl reset-failed huahai-history-indexer; systemctl start huahai-history-indexer`，看 journal 出现 `IDLE` 且 `contract_hash` 为 `39d7a31c…`**（2026-11-30 生产实际发生：12:18:08 停，约 9 分钟后手动拉起，queued 0，无数据损失）。
- **073 之后立即断言**：`contract` 必须是 `t|39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1`，指纹必须是 `8bc099a9557a88b46fb7f6e8a30b999c`。
- **不是 `t`、或 073 报错中止**（生产上 `can_read_unit` 的指纹和 073 写死的不同）：立即 `down 073_history_contract_reapprove_insurer; down 072_insurer_read_access`（073 中止时只回 072），`contract` 回到 `t`，**不要换代码**，停下报告用户（要拿新备份重算、改 073、重新演练）。
  注：§16.2 这里写的是“按 16.4 回退”，实际回退步骤在 §16.5，以本条为准。

070–073 的权限核对（§16.2）：

```bash
q "SELECT has_function_privilege('huahai_farm_runtime','farm.current_insurer()','EXECUTE'), has_function_privilege('huahai_admin_login','admin_rpc.insurer_list()','EXECUTE'), has_table_privilege('huahai_farm_runtime','farm.insurers','SELECT'), has_function_privilege('public','admin_rpc.insurer_list()','EXECUTE')"
# 期望 t|t|f|f
q "SELECT count(*) FROM pg_trigger WHERE tgname='guard_insurer_membership'"   # 期望 1
```

### 3.7 074 第 2 期

```bash
up 074_insurer_phase2 && contract
q "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)','EXECUTE'), has_function_privilege('public','admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)','EXECUTE')"
# 期望 t|f
```

### 3.8 075 第 3 期（保险大屏、扫码登录）

```bash
up 075_insurer_screen && contract
q "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_screen_identity(uuid)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.insurer_preview(uuid)','EXECUTE'), has_function_privilege('public','farm.insurer_preview(uuid)','EXECUTE')"
# 期望 t|t|f
```

075 改了扫码登录的三个函数；“养殖公司成员扫码登录仍成功”演练里没测，8.4 必测。

### 3.9 076 第 4 期（保险预警提醒）

```bash
up 076_insurer_alert_push && contract
q "SELECT has_function_privilege('huahai_farm_runtime','farm.insurer_alert_reserve(uuid,text,text,text)','EXECUTE'), has_function_privilege('public','farm.insurer_alert_reserve(uuid,text,text,text)','EXECUTE'), has_table_privilege('huahai_farm_runtime','farm.insurer_alert_deliveries','SELECT')"
# 期望 t|f|f
```

076 开头自己检查 074 已执行（否则报“076 被拒绝：074 尚未执行”）。

### 3.10 077 第 5 期（大屏幕账号）——先核执行者

```bash
q "SELECT r.rolsuper OR (pg_has_role(current_user,'huahai_admin_data_rpc_owner','MEMBER') AND pg_has_role(current_user,'huahai_admin_rpc_owner','MEMBER')) FROM pg_roles r WHERE r.rolname = current_user"
# 必须是 t；不是 t 就停，不执行 077
up 077_insurer_display_accounts && contract
q "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_display_create(uuid,text,text,text,jsonb)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.insurer_display_view()','EXECUTE'), has_function_privilege('public','farm.insurer_display_view()','EXECUTE'), has_table_privilege('huahai_farm_runtime','iam.insurer_display_accounts','SELECT')"
# 期望 t|t|f|f
q "SELECT count(*) FROM pg_proc WHERE proname LIKE '%\_before\_077'"   # 期望 5
```

077 开头自己检查 075、076 已执行。

### 3.11 077 之后的禁令

- **077 之后不要单独重跑 070、072、074 的正向脚本**：它们没有守卫，会把 077 改写过的函数写回旧版（停用保险公司不再踢人、不再停用大屏幕账号；`insurer_can_read_unit` 不认大屏幕账号和平台预览）。失败方向是“看不到”，不会多看。真要重跑，从 070 一直按顺序重跑到 077。075、076 已有守卫，077 之后会直接拒绝。

### 3.12 迁移全部完成后的总核对

```bash
contract   # t|39d7a31c…f8b1
q "SELECT to_regclass('farm.insurers'), to_regclass('iam.insurer_screen_accounts'), to_regclass('farm.insurer_alert_deliveries'), to_regclass('iam.insurer_display_accounts')"
# 四个都不为空
```

**新后端的启动检查只认 062 和 075**：farm 侧 `runtime.py` 检查 062 的四列和 `lab_document_scope_shape` 约束（缺了 `FARM_LAB_DOCUMENT_CATEGORY_CONTRACT_REQUIRED`，API 和所有 farm worker 都起不来）；后台侧 `production.py` 检查 `admin_rpc.insurer_screen_identity`（缺了 `INSURER_SCREEN_MIGRATION_REQUIRED`）。**070–074、076、077 启动时不检查**——076 没执行时保险提醒全部丢掉、事后不补；077 没执行时“大屏幕账号”页报错。所以这一步的四个 `to_regclass` 不为空是换代码的前提，靠本清单保证。

---

## 4. 换代码：API + 全部 farm worker（授权 A4）

IoT 机。

### 4.1 要切的单元（10 个 + 1 个模板 drop-in）

核查确认：现在跑在 `farm-20261129-screen` 上的就是下面 10 个，全部切到 `farm-20261129-insurer`；`market-export`、`water-analysis` 已在 screen 上，一起切。切换 / 重启顺序照上一版：

| 顺序 | 单元 | 为什么要切 |
|---|---|---|
| 1 | `huahai-iot-admin.service` | 后台 API，内嵌农事接口和小程序接口；保险全部接口、资料分类接口 |
| 2 | `huahai-farm-evaluate.service` | 与 notifications 同一 release（§16.8 要求至少 evaluate、notifications 一起切） |
| 3 | `huahai-farm-notifications.service` | **保险预警提醒由它发**；只重启 API 不会发任何保险提醒 |
| 4 | `huahai-farm-quality-reports.service` | 资料分类：资质 / 其他资料不进“机构检测原件引用”、不触发重算 |
| 5 | `huahai-farm-weather.service` | 同一份代码，保持全部单元同一 release |
| 6 | `huahai-farm-lab-documents.service` | 资料分类：识别 worker 不切，新识别结果仍写旧的扫描件提示 |
| 7 | `huahai-farm-pond-map.service` | 同上 |
| 8 | `huahai-farm-koi-routine.service` | 同上 |
| 9 | `huahai-farm-market-export.service` | 农贸市场导出；单元文件本身仍指 `farm-20261128-market`（被 drop-in 覆盖），**不要删 `farm-20261128-market` 目录** |
| 10 | `huahai-farm-water-analysis.service` | `a667005` 带的 AI 水质分析 worker |
| — | `huahai-farm-quality-reports@.service.d/`（模板） | 上一版给它放了 drop-in，本次照样加一份；当前没有实例在跑，**只加 drop-in、不启动** |

`huahai-farm-lab-documents@`、`huahai-farm-weather@` 上一版就没有 drop-in、也没有实例，本次不加。

### 4.2 写 drop-in

上一版 drop-in（清单 `/var/backups/huahai-screen-20261129/dropins.txt`，11 个文件）内容只有两行（water-analysis 那份另多一段 `[Unit] Description=…`），没有清空重设 `ExecStart=`，也没有直接写 `PYTHONPATH`（PYTHONPATH 来自 `api.env`）：

```
[Service]
WorkingDirectory=/opt/huahai-iot-releases/farm-20261129-screen/platform
EnvironmentFile=/data/import/farm-20261107/release-20261129-screen/api.env
```

**两处都要换**：`WorkingDirectory` 换成新 release；`EnvironmentFile` 的 `release-20261129-screen` 换成 `release-20261129-insurer`（只换 `/farm-20261129-screen/` 改不到它）。

**新文件名 = 每个单元在各自上一版文件名前再加一个 z**（各单元 z 数不同，不能用一个固定前缀——固定用 18 个 z 会让 admin、pond-map 的新文件排在 screen 之前而不生效）。systemd 按文件名字典序合并，`z`(0x7A) > `-`(0x2D)，z 越多越靠后；`WorkingDirectory=` 后者覆盖，`EnvironmentFile=` 是累加（靠最后一份的 PYTHONPATH 生效）。

| 目录 | 上一版（z 个数） | 本次新文件名（z 个数） |
|---|---|---|
| `huahai-iot-admin.service.d` | z×135 `-screen-20261129.conf` | z×136 `-insurer-20261129.conf` |
| `huahai-farm-evaluate.service.d` | z×17 | z×18 `-insurer-20261129.conf` |
| `huahai-farm-notifications.service.d` | z×17 | z×18 |
| `huahai-farm-quality-reports.service.d` | z×17 | z×18 |
| `huahai-farm-weather.service.d` | z×17 | z×18 |
| `huahai-farm-lab-documents.service.d` | z×17 | z×18 |
| `huahai-farm-pond-map.service.d` | z×132 | z×133 |
| `huahai-farm-koi-routine.service.d` | `zzz-screen-20261129.conf`（3） | `zzzz-insurer-20261129.conf`（4） |
| `huahai-farm-market-export.service.d` | `zz-screen-20261129.conf`（2） | `zzz-insurer-20261129.conf`（3） |
| `huahai-farm-water-analysis.service.d` | `z-screen-20261129.conf`（1） | `zz-insurer-20261129.conf`（2） |
| `huahai-farm-quality-reports@.service.d`（模板） | z×17 | z×18 |

```bash
cd /etc/systemd/system
DIRS="huahai-iot-admin huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis huahai-farm-quality-reports@"
: > "$V/dropins-insurer.txt"
for n in $DIRS; do
  d="/etc/systemd/system/$n.service.d"
  src=$(ls "$d"/*-screen-20261129.conf) || { echo "缺 $d 的 screen drop-in，停"; break; }
  [ "$(echo "$src" | wc -l)" = 1 ] || { echo "$d 不止一份 screen drop-in，停"; break; }
  dst="$d/z$(basename "$src" | sed 's/-screen-20261129\.conf$/-insurer-20261129.conf/')"   # 在上一版文件名前多加一个 z
  sed -e 's#/opt/huahai-iot-releases/farm-20261129-screen/platform#/opt/huahai-iot-releases/farm-20261129-insurer/platform#' \
      -e 's#/data/import/farm-20261107/release-20261129-screen/api.env#/data/import/farm-20261107/release-20261129-insurer/api.env#' \
      "$src" > "$dst"
  chown root:root "$dst"; chmod 644 "$dst"
  diff "$src" "$dst"                                 # 只应 WorkingDirectory、EnvironmentFile 两行不同
  grep -c 20261129-screen "$dst"                     # 期望 0
  ls "$d" | tail -1                                  # 期望就是 $dst（排在最后）
  echo "$dst" >> "$V/dropins-insurer.txt"
done
wc -l < "$V/dropins-insurer.txt"                     # 期望 11
for f in $(cat "$V/dropins-insurer.txt"); do b=$(basename "$f"); echo "$(dirname "$f" | xargs basename) z=$(expr "$b" : 'z*')"; done
# 期望 z 数与上表一致：admin 136；evaluate/notifications/quality-reports/weather/lab-documents/quality-reports@ 18；pond-map 133；koi-routine 4；market-export 3；water-analysis 2
```

- 旧的 `-screen-20261129.conf` 保留不删（回退就是删掉新的这一份）。
- 模板服务的 drop-in 在 `<名字>@.service.d/`，对所有实例生效。

### 4.3 重启并核对

```bash
systemctl daemon-reload
for u in $UNITS; do systemctl show -p WorkingDirectory --value "$u"; done | sort | uniq -c   # 期望 10 个都是新 release（重启前先看配置已生效）
systemctl restart huahai-iot-admin
systemctl restart huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather \
                  huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis
for u in $UNITS; do pid=$(systemctl show -p MainPID --value "$u"); \
  echo "$u $(systemctl is-active $u) restarts=$(systemctl show -p NRestarts --value $u) $(readlink /proc/$pid/cwd) $(tr '\0' '\n' < /proc/$pid/environ | grep ^PYTHONPATH=)"; done
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/healthz         # 200
journalctl -u huahai-iot-admin -u 'huahai-farm-*' --since '-10 min' | grep -E 'CONTRACT_REQUIRED|MIGRATION_REQUIRED|Traceback' | head
systemctl --failed --no-legend | grep huahai                                   # 期望无输出
```

判据：

- 10 个单元 `active`、`NRestarts` 不涨、cwd 和 PYTHONPATH 都在 `farm-20261129-insurer`；
- `journalctl` 没有 `FARM_LAB_DOCUMENT_CATEGORY_CONTRACT_REQUIRED`、`INSURER_SCREEN_MIGRATION_REQUIRED`、`FARM_IOT_READ_CONTRACT_REQUIRED`、`Traceback`；
- 新旧评价器不能同时跑（evaluate 只有一个进程，在新 release）。

失败：单元起不来或反复重启（都是 `Restart=on-failure`，会 5 秒一次崩溃循环；evaluate / notifications 停摆意味着塘口预警不产生、不发出）→ 立刻按 9.3 删新 drop-in、回旧 release，再查原因。

---

## 5. nginx 两层放行（授权 A5）

062 不改 nginx。本次只有保险公司的路由，外加农事通用块放行 DELETE。**两层都要加，少一层就是 404。** 现网 map 都**不是**拆分的 include，而是一份大文件里的 map；沿用以往做法：**粘进原文件对应 map 的 `}` 之前、锚定相邻行**，不新建 include。下面的行号是核查时（11-29 08:26 之后没改过）的值，动手前用 `grep -n` / `sed -n` 再看一眼。

| 层 | 机器 | 文件 | map 位置 |
|---|---|---|---|
| 农事 relay | IoT | `/etc/nginx/conf.d/02-huahai-farm-route-map.conf`（371 行） | 第 4 行 `map "$request_method:$uri" $huahai_farm_route_allowed {` 到第 339 行 `}`；第 342–371 行是 `$huahai_farm_admin_route_allowed`，**不要**放进去 |
| 农事 edge | 边缘 | `/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf`（630 行） | farm map 第 235–570 行（`}` 在 570）；其后 farm_admin 573–602、safe_request_uri 607–611、safe_referer 613–617 |
| 后台 IoT | IoT | `/etc/nginx/conf.d/01-huahai-admin-route-map.conf`（230 行） | 第 5 行 `map … $huahai_admin_route_allowed {` 到第 230 行 `}`；没有 `default` 行（未命中即空 = 拒绝） |
| 后台 edge | 边缘 | 同上 `01-huahai-iot-admin-globals.conf` | admin map 第 5–230 行（`}` 在 230） |

- 边缘那一份文件里两个 map 都要改：**先改下面的 farm map（570 之前），再改上面的 admin map（230 之前）**，免得先插 admin 的 18 行把 farm 的行号推后。
- locations：relay 在 `/etc/nginx/snippets/huahai-farm-relay.locations.conf`（被 `huahai-iot-admin-relay.conf` 的 `server { listen 172.17.228.115:18081; }` include）；edge 在 `/etc/nginx/snippets/huahai-farm-edge.locations.conf`（被 `iot-admin.huahainongke.com.conf` include，`proxy_pass` 到 `172.17.228.115:18081`）。
- 检查与重载：IoT `nginx -t && nginx -s reload`；边缘是宝塔 nginx：`/www/server/nginx/sbin/nginx -c /www/server/nginx/conf/nginx.conf -t && /www/server/nginx/sbin/nginx -c /www/server/nginx/conf/nginx.conf -s reload`。

### 5.1 要加的行（来源都在仓库里；`deploy/nginx/` 下的两份是 `.conf`，不是 `.example`）

| 层 | 来源文件 | 行 | 条数 | 内容 |
|---|---|---|---|---|
| 后台 edge + IoT | `deploy/nginx-admin-route-map.conf.example` | 144–161 | 18 | 第 1 期 13 条（catalog、grant-options、列表 / 新建 / 修改、人员三条、授权四条、unit-matrix）+ 第 2 期 `…/members/{id}/unbind-wechat` 1 条（第 152 行）+ 第 5 期 `display-accounts` 4 条（第 158–161 行）。**没有 DELETE** |
| 农事 edge + relay | `deploy/farm/nginx-farm-route-map.conf.example` | 15–17、19–33、35 | 19 | 第 1 期 `/insurer/me`、`/insurer/units`、`/insurer/units/{uuid}`；第 2 期 14 条（home、读数 / 曲线 / 设备、预警三条、AI、养殖记录、照片、资料、天气、`POST …/media/{uuid}/access`、`GET /insurer/media/{uuid}/download`）；第 3 期 `…/stations/{uuid}/geometries`；第 4 期 `PATCH /insurer/me`（第 34 行是注释） |
| 农事 edge + relay | `deploy/nginx/farm-alerts-v2-routes.conf` | 17–18 | 2 | `GET /insurer/me/alert-channels`、`POST /insurer/me/alert-subscriptions` |
| 农事 edge + relay | `deploy/nginx/farm-oa-binding-routes.conf` | 10–11 | 2 | `POST /insurer/me/alert-channels/wechat-oa/bind-token`、`DELETE /insurer/me/alert-channels/wechat-oa` |

合计：后台每层 18 条，农事每层 23 条。粘之前 `grep -c 'insurer' <文件>` 应为 0（核查时两层都没有任何 insurer 行）；粘之后 farm map 里 insurer 行 23、admin map 里 18。

不用新加的：扫码登录、`POST /api/iot/admin/v1/auth/login`、`/oa/bind`、`/oa/callback` 沿用已有放行；`as_insurer` 是查询参数，map 按 `$uri` 判断；`/screens/insurer` 是前端路径。

### 5.2 农事通用块放行 DELETE（用户 2026-11-29 同意）

**现状**：两层的 `location /api/iot/farm/v1/ { if ($huahai_farm_route_allowed = 0) { return 404; } limit_except GET POST PUT PATCH { deny all; } … }` 都不放行 DELETE。farm map 里**已经登记**了 2 条 DELETE（2026-11-20 服务号绑定加的：`DELETE …/organizations/{uuid}/me/alert-channels/wechat-oa` 本人解绑、`DELETE …/organizations/{uuid}/alert-recipients/{uuid}/wechat-oa` 管理者替人解绑），但被 `limit_except` 拦成 403——现网这两个解绑服务号接口事实上不可用（relay access log 里 DELETE 请求 0 条，从没人用到）。本次 5.1 又加了第 3 条 `DELETE /insurer/me/alert-channels/wechat-oa`（保险人员自己解绑服务号，8.6 第 4 步要用）。

**改的位置**（只改这两处，不改别的 location）：

| 层 | 机器 | 文件 | 位置 |
|---|---|---|---|
| relay | IoT | `/etc/nginx/snippets/huahai-farm-relay.locations.conf` | 通用 `location /api/iot/farm/v1/ {` 块里的 `limit_except`（`nginx -T` 输出第 1039 行；对应仓库示例 `deploy/farm/nginx-farm-relay.locations.conf.example` 第 88 行） |
| edge | 边缘 | `/etc/nginx/snippets/huahai-farm-edge.locations.conf` | 通用 `location /api/iot/farm/v1/ {` 块第 82 行（与仓库示例 `nginx-farm-edge.locations.conf.example` 第 82 行相同） |

改法（每层一行）：

```nginx
limit_except GET POST PUT PATCH { deny all; }
# 改成
limit_except GET POST PUT PATCH DELETE { deny all; }
```

```bash
# 动手前确认：这一行确实在通用 /api/iot/farm/v1/ 块里，且同一块的第一行是 map 判断
grep -n -A2 'location /api/iot/farm/v1/ {' <snippet 文件>   # 期望紧跟 if ($huahai_farm_route_allowed = 0) { return 404; } 和 limit_except GET POST PUT PATCH
grep -c 'limit_except GET POST PUT PATCH {' <snippet 文件>   # 记下现有处数；只改通用块那一处（用行号定位，sed -i '<行号>s/PATCH {/PATCH DELETE {/'）
```

**为什么安全**：方法与路径由 map 一起判（键是 `"$request_method:$uri"`），`if (… = 0) { return 404; }` 在 `limit_except` 之前生效。放开 `limit_except` 之后，只有 map 白名单里登记过的 DELETE 能到后端——白名单里 DELETE 只有上面 3 条，都是“解绑服务号”；其他任何 DELETE 请求在 map 那一步就是 404，和现在一样。后端照常按会话鉴权。媒体下载等其他 location 不动。

**后台通用块不改**：两层后台 admin 通用 location 是 `limit_except GET POST PATCH PUT`，不含 DELETE；本次后台 18 条路由里没有 DELETE，所以后台不需要、也不改。

### 5.3 文件下载

edge 的 `…/media/{uuid}/download` 块显式透传 `X-Farm-Media-Grant`、`proxy_cache off`；保险的 `/insurer/media/{uuid}/download` 落到通用 `/api/iot/farm/v1/` 块，该块没写这个头，但 nginx 默认透传客户端请求头（没有 `proxy_pass_request_headers off`），两层都没开 `proxy_cache`。核查结论：不用改，8.3 第 3 步实测下载。

### 5.4 每一层的做法与判据

```bash
# 第 2 节已存副本；粘入 5.1 对应行、改 5.2 那一行
nginx -t && nginx -s reload            # 边缘用宝塔 nginx 的完整命令
```

`-t` 失败就不 reload，把 `$V/` 里的副本拷回去。

两层都改完后，未登录探测（不带 Cookie；后台和农事都是现网域名 `iot-admin.huahainongke.com`，不新增域名）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://iot-admin.huahainongke.com/api/iot/admin/v1/insurers
curl -s -o /dev/null -w '%{http_code}\n' https://iot-admin.huahainongke.com/api/iot/farm/v1/insurer/home
curl -s -o /dev/null -w '%{http_code}\n' -X PATCH https://iot-admin.huahainongke.com/api/iot/farm/v1/insurer/me
curl -s -o /dev/null -w '%{http_code}\n' -X DELETE https://iot-admin.huahainongke.com/api/iot/farm/v1/insurer/me/alert-channels/wechat-oa
curl -s -o /dev/null -w '%{http_code}\n' -X DELETE https://iot-admin.huahainongke.com/api/iot/farm/v1/insurer/home   # 没登记的 DELETE
```

判据：前四条是 401 / 403 且由后端返回（第四条以前是 nginx 的 403，现在应是后端的 401 JSON），**不能是 404**（404 = 某一层没加或放错 map）；最后一条没登记的 DELETE 必须是 404。

---

## 6. 网页（授权 A6）

静态目录：**边缘机 `/var/www/huahai-iot-admin/dist/api/`**（vhost `iot-admin.huahainongke.com.conf` 第 27 行 `root /var/www/huahai-iot-admin/dist/api;`）。核查时 `index.html`（root:root 644，11-29 12:49）引用 `assets/index-Daq3l5_m.js`、`assets/index-D5bdBPhK.css`，assets 下 2033 个文件。

1. 本机构建（干净目录）：

   ```bash
   cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-release-20261129-insurer/admin-web
   npm ci
   npm run typecheck
   npm run build:api                          # 产物在 dist/api；带 verify-css-order、verify-screen-map 检查；不要用 demo
   grep -o 'assets/index-[^"]*\.js' dist/api/index.html   # 记下新入口 js 名
   find dist/api -name '._*' -o -name '.DS_Store' | wc -l  # 期望 0
   ```

   判据：build 成功（包括自带检查）。
2. **增量上传，不覆盖、不删旧的带 hash 文件，先不传 `index.html`；排除 macOS `._*` 资源分叉文件**（11-29 那次上传带进去了 168 个，见 10.7）：

   ```bash
   export COPYFILE_DISABLE=1
   rsync -av --ignore-existing --exclude index.html --exclude '._*' --exclude '.DS_Store' \
     -e 'ssh -i ~/.ssh/aimaimai_deploy -o IdentitiesOnly=yes' dist/api/ root@8.163.16.32:/var/www/huahai-iot-admin/dist/api/
   ```

   不用 rsync 时，打包也要 `COPYFILE_DISABLE=1 tar --exclude='._*' --exclude='.DS_Store' -czf …`。上传后在边缘核对：`find /var/www/huahai-iot-admin/dist/api -name '._*' -newer "$V/web-index.before.html" | wc -l` 为 0（只看本次新增的；已有的 168 个不在本次处理范围）。
3. 第 2 节已存 `web-index.before.html`；确认存在后，**最后一步**换 `index.html`：

   ```bash
   rsync -av -e 'ssh -i ~/.ssh/aimaimai_deploy -o IdentitiesOnly=yes' dist/api/index.html root@8.163.16.32:/var/www/huahai-iot-admin/dist/api/index.html
   # 边缘上：chown root:root、chmod 644，与原来一致
   ```

4. 判据：`curl -s https://iot-admin.huahainongke.com/ | grep -o 'assets/index-[^"]*\.js'` 是新入口名、入口 js 200；浏览器强制刷新后，平台超管侧栏出现“保险公司”。
5. 必须在第 4 节之后：新网页靠新后端的 `station_options` 决定能不能选“基地”归属，旧后端上不报错但功能不全。

---

## 7. 小程序（A7 上传、A8 体验版、A9 提审、A10 发布，各自单独授权）

**在后端、nginx、网页都上线并核对通过之后再上传。**旧版小程序遇到保险人员会停在“我的公司”页，不报错；旧版不带 `category` 保存时后端按检测报告处理，所以后端先上没问题。

### 7.1 上传前

```bash
cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261129-insurer
git status --short && git rev-parse --short HEAD      # 期望干净、fe2b59b
git merge-base --is-ancestor 0a99192 HEAD && echo contains-0.6.4   # 线上开发版 0a99192 已包含
```

- `miniprogram/config.js` 是 gitignore 的，这个 worktree 里没有。**从 `huahai-iot-miniapp-release-20261128/miniprogram/config.js` 拷**（分支 `claude/mini-release-20261128` @`0a99192`，就是上传 0.6.4 的目录），再把 `version` 字段改成 7.2 定的版本号，其他键不动：

  ```bash
  cp ../huahai-iot-miniapp-release-20261128/miniprogram/config.js miniprogram/config.js
  # 原内容：{"apiBaseUrl": "https://iot-admin.huahainongke.com/api/iot/farm/v1", "localTest": false, "alertDrillRunId": "", "version": "0.6.4-rc.20261129"}
  # 把 "version" 改成 "<7.2 定的版本号>"
  cat miniprogram/config.js     # 确认 apiBaseUrl 是正式后台域名、localTest=false、版本号已改
  git status --short            # 仍为空（config.js 被忽略）
  ```

  不能用的（接口地址不同或本地测试）：`huahai-iot-miniapp`、`alert-rule-center-20261022`、`history-20261105`、`pond-alerts-20261019`、`koi-disease-20261128`、`pathogen-20261128` 下的 config.js。
- 检查：

  ```bash
  cd miniprogram && npm run check                  # 期望 PASS: 161 JavaScript syntax, 98 JSON, 51 routes, …
  node --test ../tests/*.test.cjs                  # 期望 394 全过
  ```

  `npm test` 的 61 条失败是基线已有（10.3），不阻塞。
- 在微信开发者工具或真机上走一遍：养殖公司账号进“我的公司”、塘口“检测资料”；保险测试账号进保险首页（第 8 节建好测试账号后再走保险这一半）。

### 7.2 版本号（先问用户）

定为 **`0.6.5-rc.20261130`**（用户 2026-11-29 交执行人定；日期按服务器所在中国时间 11-30）：仓库已有 `v0.6.3-rc.20261129`、`v0.6.4-rc.20261129` 两个标签（都已包含在本分支里），两个都上传过开发版（0.6.4 取代 0.6.3）。服务器日期已是 11-30，版本号里的日期写 `20261129` 还是 `20261130` 由用户定。
定了以后在 `fe2b59b` 打标签 `v<版本号>`（§16.6 要求上传前提交并打标签；以往标签都未推送）。

### 7.3 上传 → 体验版 → 提审 → 发布

上传方式：用本机微信开发者工具的命令行 `/Applications/wechatwebdevtools.app/Contents/MacOS/cli`（上次 0.6.4 就是这样上传的；开发者工具数据目录里有一个账号 11-29 18:23 活动过，说明已登录过）：

```bash
/Applications/wechatwebdevtools.app/Contents/MacOS/cli upload \
  --project /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261129-insurer \
  -v '<版本号>' -d '保险公司查看授权 + 资质与检测资料分类'
```

用的是哪个微信账号、该账号有没有上传权限【需用户提供 / 确认 #9】；设体验版 / 提审 / 发布要用户在 mp.weixin.qq.com 操作。

| 步骤 | 判据 | 失败 / 回退 |
|---|---|---|
| A7 上传开发版，版本号同 7.2，备注写“保险公司查看授权 + 资质与检测资料分类” | 公众平台版本管理里出现这个开发版 | 重新上传即可 |
| A8 设为体验版 | 体验者扫码打开是新版：养殖账号塘口“检测资料”带“公司 / 基地 / 本塘”标签；保险测试账号冷启动直接进保险首页，“我的”页有扫码登录大屏、预警提醒设置；保险塘详情资料按“资质证照 / 检测报告 / 其他资料”分组（8.8） | 体验版切回上一开发版 |
| A9 提交审核 | 审核中 | 撤回审核 |
| A10 审核通过后发布 | 线上版是新版本号 | 公众平台版本回退 |

### 7.4 空窗期（从第 4 节换代码起，到 A10 新版小程序发布为止）

- **后台先不要新建公司级、基地级、资质证照或其他资料，也不要把已有检测报告改成资质 / 其他。**旧版小程序看塘口“检测资料”时会把这些列出来，但点开提示“多样本资料未完整读取，请重新读取”，打不开（不会写坏数据，旧版的保存会被后端 409 拒绝）。确实要建，就得接受旧版打不开并通知用户升级。
- 一旦库里有了这类资料，**062 就不能再回退**（9.7）。
- 这条只影响养殖公司自己的人；保险那一路由后端过滤，与小程序版本无关。
- 保险人员：真实保险公司的人等新版小程序发布后再开（旧版没有保险分包入口）。

---

## 8. 上线后核对（A11：在生产建测试数据，先问用户）

### 8.1 契约与进程

```bash
contract       # t|39d7a31c…f8b1
q "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"   # 8bc099a9…
```

4.3 的单元循环再跑一次，10 个全部 `active`、cwd 在新 release、`NRestarts` 没涨。

### 8.2 保险后台页能打开

- 平台超管：侧栏有“保险公司”，列表能打开；有到期的显示“还剩 N 天”（30 天内警示色）。
- 公司管理员：侧栏没有“保险公司”；直接调 `GET /api/iot/admin/v1/insurers` 403 `ROLE_FORBIDDEN`。
- 普通养殖账号 `GET /api/iot/farm/v1/me` 照常 200、`insurer` 为 `null`。

### 8.3 建一家测试保险公司走查

§16.8 要求用平台自己的测试手机号、演练塘。核查到的生产塘（共 9 口）：

- 平台公司“华海农科（平台）”只有 1 口：**测试1塘**（编号“测试1”，阳江永兴基地）——以往上线走查都用它。
- 多口塘且在用的基地只有：“华海功能验收公司（模拟）”的 1号塘、2号塘（同一基地）；“华海锦鲤”（演示公司）的 1/2/3 号锦鲤池。另外“系统验收公司20261115”“界面流程验收20261115”是 INACTIVE。

**已定（用户 2026-11-29：“自己建几个数据去里面测试，测完之后删除就行”）**：走查数据由执行人自己建、测完删。整基地授权用“华海功能验收公司（模拟）”那个 2 口塘的基地（模拟公司，不碰真实养殖公司）；测试资料只建在这家模拟公司的塘上，走查完连同测试保险公司一起删（资料在后台删除）。测试保险人员用一个不属于任何养殖公司的测试手机号登记（071 手机号互斥，确保不与真实人员冲突）。
执行人能自己验的：后台建保险公司 / 授权 / 大屏幕账号、平台超管“预览大屏”（第 5 步）、大屏幕账号用账号密码登录保险大屏（8.5 后半）、接口层口径（用预览会话请求 `/insurer/…`）、资料分类显示（8.8 大屏部分）。**需要真人微信的步骤（第 2、6 步小程序登录与会话、8.4 养殖公司成员扫码登录大屏、8.5 保险人员扫码、8.6 真发一次服务号提醒、8.8 小程序部分）留给用户在体验版真机走查**，执行人在部署记录里列出未验项。

1. 建测试保险公司 → 加测试人员 → 给上面定的基地开**整基地授权**，勾“报告和检测资料”和“预警”。记下保险公司编号 `<insurer_id>`（8.9 删除要用）。
2. 保险人员用体验版小程序登录：冷启动直接进保险首页，`GET /api/iot/farm/v1/insurer/home` 200。
3. **资料口径**：在这家养殖公司建资料时只能用测试塘、且要符合 7.4 的空窗期约束——空窗期内只核对“塘级检测报告能看到、能下载”；要验证“公司级 / 基地级看不到”，等新版小程序发布后再建公司级、基地级各一份测试资料核对。
   **期望：即使是整基地授权，基地级资料也看不到，公司级也看不到，只看得到直接挂在这口塘上的资料（资质、检测报告、其他都算）。提醒用户：这是他 2026-11-29 定的口径（“只看挂在这口塘上的……公司级、基地级的看不到”）；要改只是改一个查询条件，但要重新审查发布。**
4. 养殖公司的人 `GET /api/iot/farm/v1/insurer/home` 404、`/insurer/units` 200 且 `groups=[]`；小程序照常进“我的公司”。
5. 平台超管点“预览大屏”：新标签页范围与这家保险公司的人一致、有“预览”提示；非平台超管带 `as_insurer` 请求 `/insurer/…` 404。
6. 停用测试保险人员 → 他的旧小程序会话立即 401；点“解除微信绑定” → 人员行显示“还没登录过”。

### 8.4 养殖公司成员扫码登录大屏仍成功（演练没测，必做）

找一个现有养殖公司成员，用小程序扫电脑上的登录二维码 → 照旧进原来的后台或大屏。
**失败**：075 改的扫码函数有问题，影响所有养殖公司的人登录电脑——立即报告用户，按 9.1–9.4 回小程序、网页、代码、nginx，再按 9.5 依次回 077 → 076 → 075（先导出两份名单；要不要继续往下回，问用户）。

### 8.5 保险扫码登录与大屏幕账号

- 测试保险人员小程序扫码 → 浏览器进 `/screens/insurer`，顶栏是保险公司名；地址栏改 `/organizations` 仍回保险大屏；直接调后台其他接口 403 `INSURER_SCREEN_ONLY`。
- 给测试保险公司建一个大屏幕账号（密码只在建好时显示一次），后台登录页用账号密码登录 → 进 `/screens/insurer`，内容与扫码登录看到的一致。
- **“一直登录”**（IoT 机，用 `q`）：

  ```sql
  SELECT idle_expires_at - issued_at, absolute_expires_at - issued_at
    FROM iam.admin_sessions WHERE user_id = '<大屏幕账号 admin_user_id>' AND revoked_at IS NULL;   -- 两个都约 3650 天
  SELECT count(*) FROM farm.business_users WHERE linked_admin_user_id = '<大屏幕账号 admin_user_id>'; -- 0
  ```

  开着页面超过 15 分钟仍在线（页面每 5 分钟续期一次）；改名不掉线；重设密码 → 旧屏幕立即退出。
- 停用测试保险公司 → 它的人的小程序、保险大屏、大屏幕账号全部退出，大屏幕账号登录失败；恢复后大屏幕账号能直接登录（保险人员重新扫码）。

### 8.6 真发一次预警提醒

1. 测试保险人员在小程序“我的”页绑定服务号、增加小程序提醒次数；后台“保险公司 → 人员”的“预警提醒”一列与实际一致。
2. 让测试塘真出一次水质预警：服务号、小程序订阅各收到一条，能点开进保险预警详情，内容没有阈值和人名。
3. 同一条预警在养殖公司的小程序和后台预警详情里，通知名单、处理过程、预警设置接收人里都没有这个测试保险人员。
4. 保险人员在“我的”页解除服务号绑定成功（`DELETE /insurer/me/alert-channels/wechat-oa`，靠 5.2 放行 DELETE，两层都要通）。顺带核对养殖公司那边原有的两个解绑服务号（本人解绑、管理者替人解绑）现在也能用了（以前被 nginx 拦成 403）。
5. 平台对他“解除微信绑定” → 他扫码登录的保险大屏退回登录页。

**8.6 全部通过后才给真实保险公司开。**

### 8.7 `a667005` 的大屏改动仍正常

`a667005` 的大屏改动（指挥大屏面板、增氧建议、AI 水质分析）在本次代码里与 `a667005` 逐字相同（合并审查已核）。上线后打开指挥大屏和单塘大屏（测试1塘塘口页左右对半、“AI预警与处置”标题），页面布局、增氧建议、“AI 分析”显示与换代码前一致；`huahai-farm-water-analysis` 在新 release 上 `active`。
资料分类在指挥大屏：某口塘“品质与安全检测”按资质证照 / 检测报告 / 其他资料三段显示，预览、下载正常。发布瞬间正开着“更多资料”的大屏翻页会 409（游标已变化），刷新即可。

### 8.8 保险大屏、小程序里资料按分类显示（用户 2026-11-29 定）

用户 11-29 定：保险人员看到的资料要分“资质证照 / 检测报告 / 其他资料”。实现在平台 `eb66078`、小程序 `fe2b59b`。

- **保险大屏**（`/screens/insurer` 塘口面板“资料”）：每条资料副标题是它的分类名，格式“标题 资质证照 · 时间”（以前统一写“检测资料”）；按资质证照 → 检测报告 → 其他资料排，同一类保持后端顺序；养殖报告仍排在最前、副标题仍是日期范围。
- **小程序保险塘详情**（`insurer/unit`）：资料按资质证照 → 检测报告 → 其他资料分组，只显示有资料的组，没有统一的“检测资料”小标题了；没有标题的资料用分类名当标题；分组后点开的是对的那一条（图片预览无保存菜单）；缺分类或不认识的按检测报告。
- 走查分两段（受 7.4 空窗期约束）：
  - 空窗期内：测试塘上只有塘级检测报告 → 大屏每条显示“检测报告”，小程序只出“检测报告”一组。
  - A10 新版小程序发布后：在测试塘上各建一份**塘级**资质证照、其他资料，大屏三类都标对、排序对，小程序出三组、顺序对、点开对；再核对公司级 / 基地级资料不出现（8.3 第 3 步）。这几份测试资料走查完删掉或按用户意见保留。

### 8.9 测试数据收尾：删除测试保险公司（授权 A12）

用户 2026-11-29 定：走查建的测试保险公司用完删掉。平台后台和 `admin_rpc` 没有“删除保险公司”的功能（070–077 只有建、改、停用 / 恢复），所以用运维脚本 `sql/ops/delete_insurer_test_data.sql`（新 release 目录里有，1.3 第 4 条已确认）。

脚本要点（读自脚本头注释）：

- **前提：这家保险公司已在平台后台停用（`status = SUSPENDED`），没停用一律拒绝**。停用那一步（077 的 `admin_rpc.insurer_update`）会作废这家人员的小程序 / 电脑会话、把大屏幕账号的电脑账号改成 `DISABLED`，脚本在那之后做删除。
- 必须以超级用户或带 BYPASSRLS 的角色执行（几张表开了强制行级安全）——`huahai_owner` 是 SUPERUSER，满足。
- 单个事务，任何一步出错整体回滚。删除范围：这家的预警发送记录、订阅额度、授权（连带授权的基地 / 塘关系）、大屏幕账号登记、人员关系；逐个处理这家的人：服务号绑定删掉，再试着把人整个删掉（保险扫码电脑账号登记、小程序会话、微信身份、手机绑定挑战、`business_users`）——他在养殖公司那边留有任何历史时删不掉，人原样保留（只是不再是保险人员）；还在别家保险公司的人只删本家的行。最后删 `farm.insurers` 本行。
- **电脑账号（大屏幕账号的、被删掉的人的保险扫码电脑账号）不物理删除**，按项目惯例（同 019 `admin_rpc.release_shadow_phone`）“退役”：作废全部电脑会话、删手机号身份、状态改 `DISABLED`、登录名改 `released_<账号编号去掉横线>`（原登录名放开可复用）。原因：角色分配 `iam.user_roles` 是保留的历史（删除会被触发器拒绝），`iam.login_events`、`iam.admin_session_tokens` 是只增不改的表。
- 保留不删：`iot.audit_logs`、`iam.security_audit_events`、`iam.login_events`、`iam.admin_session_tokens`、`iam.idempotency_requests`、`farm.person_claim_events`。脚本自己再记一条 `iam.security_audit_events`（`action = ops.insurer.delete_test_data`）。养殖公司的数据（公司、基地、塘、预警、资料等）一律不动。

步骤（IoT 机，`R` / `PG` / `q` 同前）：

1. **先在平台后台“保险公司”里停用这家测试保险公司**，确认状态：

   ```bash
   q "SELECT insurer_id, name, status FROM farm.insurers"     # 只应有这一家测试保险公司，status=SUSPENDED
   ```

2. 记下要退役的电脑账号（删完就查不到对应关系了）：

   ```bash
   I_ID='<insurer_id>'
   q "SELECT 'display', admin_user_id FROM iam.insurer_display_accounts WHERE insurer_id='$I_ID'
      UNION ALL SELECT 'screen', a.admin_user_id FROM iam.insurer_screen_accounts a JOIN farm.insurer_members m ON m.user_id=a.user_id WHERE m.insurer_id='$I_ID'" \
     | tee "$V/insurer-test-accounts.txt"
   ```

3. 先试跑，再真跑（经 `docker exec -i` 从标准输入喂入；脚本要求编号和名称都对上，`dry_run` 只认 0 / 1；退役前会自查每个电脑账号确实只是这家的大屏幕账号或保险扫码账号、没有 VIEWER 以外的在用角色，不满足整体回滚）：

   ```bash
   I_NAME='<测试保险公司名称，与第 1 步查到的完全一致>'
   PG -v insurer_id="$I_ID" -v insurer_name="$I_NAME" -v dry_run=1 < "$R/sql/ops/delete_insurer_test_data.sql"   # 试跑：打印每张表影响行数后整体回滚
   ```

   试跑判据：rc=0；NOTICE 以“【试跑，结束后整体回滚，库里不变】保险公司「…」(…)：”开头并列出每张表行数，最后一行是“试跑结束：已整体回滚，库里没有任何改动。”。`dry_run` 一定写成 `=1` / `=0`（只写 `-v dry_run` 不带 `=` 会被当成没传、直接真执行）。核对试跑打印的行数合理（只涉及这一家：人员数、授权数、大屏幕账号数与走查时建的一致），再真跑：

   ```bash
   PG -v insurer_id="$I_ID" -v insurer_name="$I_NAME" -v dry_run=0 < "$R/sql/ops/delete_insurer_test_data.sql"
   ```

   真跑判据：rc=0，汇总 NOTICE 以“已删除保险公司「…」(…)：”开头，列出发送记录 …、订阅额度 …、授权 …、大屏幕账号登记 …、人员关系 …、服务号绑定 …；人员删除 … / 保留 … / 仍在别家 …；电脑账号退役 …”，原样记进部署记录。报“只能删除已停用（SUSPENDED）的保险公司”就回第 1 步；其他报错整体已回滚，停下报告。
4. 删后核对：

   ```bash
   q "SELECT (SELECT count(*) FROM farm.insurers WHERE insurer_id='$I_ID'),
             (SELECT count(*) FROM farm.insurer_members WHERE insurer_id='$I_ID'),
             (SELECT count(*) FROM farm.insurer_grants WHERE insurer_id='$I_ID'),
             (SELECT count(*) FROM iam.insurer_display_accounts WHERE insurer_id='$I_ID'),
             (SELECT count(*) FROM farm.insurer_alert_deliveries WHERE insurer_id='$I_ID')"     # 0|0|0|0|0
   # 第 2 步记下的每个电脑账号：
   q "SELECT user_id, status, login_name FROM iam.admin_users WHERE user_id IN ('<id1>','<id2>')"   # 都是 DISABLED、released_…
   q "SELECT count(*) FROM iam.admin_sessions WHERE user_id IN ('<id1>','<id2>') AND revoked_at IS NULL"   # 0
   q "SELECT count(*) FROM iam.security_audit_events WHERE action='ops.insurer.delete_test_data' AND target_hint='$I_ID'"   # 1
   ```

   再用测试手机号登小程序：不再进保险首页；后台“保险公司”列表里没有这家。养殖公司那边（测试塘、预警、资料）照旧。

---

## 9. 回退

**顺序：先回小程序 → 网页 → 代码 → nginx，再回库 077 → 076 → 075 → 074 → 073 → 072 → 071 → 070，062 最后回或不回。**
新代码还在跑时回 075 / 077 / 062 会出错（每个后台请求都调保险身份函数；启动检查要 062 的列），所以库一定在代码之后回。

### 9.1 小程序

体验版切回上一开发版；已提审的撤回审核；已发布的在公众平台回退到上一线上版本。无数据影响。

### 9.2 网页（边缘机）

```bash
cp /var/backups/huahai-release-20261129-insurer/web-index.before.html /var/www/huahai-iot-admin/dist/api/index.html   # 旧 hash 资源没删，直接生效
chown root:root /var/www/huahai-iot-admin/dist/api/index.html; chmod 644 /var/www/huahai-iot-admin/dist/api/index.html
```

### 9.3 代码（IoT 机）

```bash
xargs rm -v < /var/backups/huahai-release-20261129-insurer/dropins-insurer.txt      # 11 个新 drop-in
systemctl daemon-reload
systemctl restart huahai-iot-admin
systemctl restart huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather \
                  huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis
```

判据：每个单元 cwd 回到 `farm-20261129-screen`（与 `$V/units-before.txt` 一致）、`active`。新 `api.env`、release 目录留着不删（无害）。
代码回退点：全部回退 → `a667005`（上一版目录现成）；“只回保险、保留 062” → `76ad89b`，**没有现成的 release 目录**，要另外打包；“只回 062、保留 070–077” 没有可用的代码版本（`9de9125` 不含 `a667005` 的大屏改动，不能用）。合并后的代码同时依赖两组迁移，**不能只回一组库而保留合并后的代码**。

### 9.4 nginx

两层分别把第 2 节存的副本（IoT：两份 map + relay snippet；边缘：globals.conf + edge snippet）拷回去，或删掉第 5 节加的行、把 `DELETE` 从 `limit_except` 里去掉，然后 `nginx -t` 再 reload（边缘用宝塔 nginx 完整命令）。只回代码时这些行留着也无害（旧 API 返回 404）；DELETE 放行只对 map 里登记的 3 条有效，留着也无害（旧代码上保险那条 404，养殖公司两条本来就是旧代码的接口）。

### 9.5 库：077 → 070（IoT 机）

> **契约短暂为 f 的回退（073→072 等）之后，同样要手动拉起 `huahai-history-indexer` 并核对 `IDLE` + 正确 `contract_hash`（见 3.5）。**

**先导出名单（回退前，表一删就没了）**：

```bash
q "COPY (SELECT display_account_id, insurer_id, admin_user_id, name, status, created_by, created_at FROM iam.insurer_display_accounts) TO STDOUT WITH CSV" \
  > /root/insurer_display_accounts_$(date +%Y%m%d%H%M).csv      # 大屏幕账号名单（不含密码、手机号）
q "COPY (SELECT admin_user_id, user_id FROM iam.insurer_screen_accounts) TO STDOUT WITH CSV" \
  > /root/insurer_screen_accounts_$(date +%Y%m%d%H%M).csv        # 075 保险扫码电脑账号名单
chmod 600 /root/insurer_*_accounts_*.csv
```

然后（再核一次执行者角色，同 3.10，必须 `t`）：

```bash
down 077_insurer_display_accounts && contract     # t
down 076_insurer_alert_push && contract            # t
down 075_insurer_screen && contract                # t
down 074_insurer_phase2 && contract                # t
down 073_history_contract_reapprove_insurer && contract   # 此时短暂 f，属预期，紧接着执行 072 回退
down 072_insurer_read_access && contract           # t|39d7a31c…f8b1
q "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"   # fdbf62fee8e95e2250e68515e2652b14
down 071_insurer_phone_exclusive && contract       # t
down 070_insurers && contract                      # t（070 回退前再问一次用户）
```

- 每个回退文件都有顺序守卫，上层还在时拒绝；报“被拒绝”就按顺序先回上层。
- **077 回退停用全部保险大屏幕账号**（自检：有账号没能停用就报“077 回退被拒绝：有大屏幕账号没能停用”并整体回滚）；**075 回退停用全部保险扫码电脑账号**；076 回退丢掉服务号绑定、订阅额度、保险发送记录；074 回退不恢复已作废的会话；**070 回退删掉全部保险公司、人员和授权**（审计日志保留）。
- 只想下线功能、保留数据：回代码 + 回 077 → 072 即可，070、071 留着。
- 回退后再上线时恢复账号：按 §16.7“回退 075 后再执行 075”和 §16.9“回退 077 后再执行 077”的恢复 SQL，用上面导出的两份 CSV。

### 9.6 迁移中途失败（代码还没换）

> **契约短暂为 f 的回退（073→072 等）之后，同样要手动拉起 `huahai-history-indexer` 并核对 `IDLE` + 正确 `contract_hash`（见 3.5）。**

旧代码在跑，回库安全：从已执行的最后一个开始倒着回，回到“执行前”的状态。例如 073 断言失败：只回 073、072（3.5–3.6）。076 失败：076 自己整体回滚，不用回；要不要连 075 → 070 一起回，问用户。

### 9.7 062：最后回，或不回

```bash
down 062_lab_document_category && contract
```

- 脚本先锁 `farm.lab_documents` 再检查：**库里已有资质 / 其他资料、公司级 / 基地级资料、或填了有效期时会被拒绝**，不删任何数据。这时不回 062，只回代码（062 对旧后端无害；旧后端看不到公司级 / 基地级资料，但数据还在）。
- 判据：rc=0、契约 `t`；`lab_documents` 没有 `category` 列。

---

## 10. 已知遗留（不阻塞上线）

### 10.1 两条新增后端测试失败（基线 136 → 138）

1. `tests/admin/test_safe_logging_templates.py::…[edge]`：共同祖先 `514fe78` 把 `deploy/farm/nginx-admin-edge-farm-vhost.conf.example` 改成 `SAMEORIGIN` / `frame-ancestors 'self'` / `frame-src 'self' blob:`，`deploy/nginx-admin-edge-vhost.conf.example` 没跟着改，用例比对两份示例就失败。只是部署示例文件不一致，和代码无关（M-2）。上线以现网实际 nginx 为准。同步示例还是改用例，由用户定。
2. `tests/farm/test_role_system_013_postgres.py::test_mirror_equals_python_after_013_to_016_and_after_rerunning_013`：测试数据污染。资料分类的 `tests/admin/test_screen_pond_documents_category.py` 提交一条 SCREEN_VIEWER 成员且不清理，之后这个用例重跑 013（013 的约束不含 SCREEN_VIEWER）就失败；全新库单独跑能通过。不是代码问题（M-6 的后半）。

### 10.2 admin-web 8 条基线失败

`CommandScreen.aeration.test.tsx` 3 条、`ScreenDisabledEntries.test.tsx` 5 条，基线 `a667005` 与合并后完全相同。`FarmPhotoRegistration` 全量跑时偶尔多失败 1 条、单独跑全过，判断是不稳定用例，与本次无关。

### 10.3 小程序 61 条基线失败

`npm test`（`../tests/*.test.js`）361 条中 61 条失败，分布在 11 个文件（account-pages、api-network、core、daily-race、media-pages、navigation、offline-feed、photos、production-time、record-time、tasks），在 `98d6e39`、`29fa639`、`4cd4a6d`、`fe2b59b` 上完全一样。

### 10.4 合并审查的 Minor

- M-1：启动检查只认 062 和 075，076 / 077 不检查（本清单 3.12 已按此写）。
- M-2：见 10.1 第 1 条。
- M-3：新用例“直接下载 404”没带凭据头，没测到“下载时重新判一次”；可补“拿凭据后把资料改成基地级再下载应 404”。
- M-4：小程序 `verify.js` 放宽后，任何被引用模块里出现 `name(` 都算通过，漏报面略大。
- M-5：`verify.js` 只查 `app.pages`，分包（insurer、koi、platform、people 共 24 页）的处理函数和文件齐全不查（这次人工核过是齐的）。
- M-6：“只回 062、保留 070–077”没有现成代码版本；见 10.1 第 2 条。

### 10.5 已由用户定的（原“待用户定”）

- 保险大屏 / 小程序显示分类名：用户 2026-11-29 定要显示，已在 `eb66078`（网页）、`fe2b59b`（小程序）实现，随本次发布，走查见 8.8。
- 现网 `limit_except` 补 DELETE：用户 2026-11-29 同意放行，本次在 5.2 做（只改农事两层通用块，后台不改）。

### 10.6 范围外记录

（来源 `docs/plans/INSURER_ACCESS_PHASE2_4_RULINGS_20261129.md` 第 5 期“范围外记录”，本次未改）

- 第 3 期遗留：通过“复用影子账号”或 019 的手机邀请单，理论上能指向 075 的保险扫码电脑账号（大屏幕账号没有手机号，不受影响）。
- 077 之后单独重跑 009 / 027 / 029 / 030 / 001 / 128 / 129 会覆盖 077 给通用账号管理函数加的包装层——和 3.11 一样，正式环境不要单独重跑旧迁移。
- 另：为保险人员建的 `farm.business_users` 行回退时不删（§16.5）。

### 10.7 服务器核查的意外发现（是否处理待用户定，本次不动）

1. **边缘网页目录有 168 个 macOS `._*` 资源分叉文件**（`/var/www/huahai-iot-admin/dist/api/._index.html`、`._assets` 等，都是 11-29 以后上传带进去的），公网可直接访问（`https://iot-admin.huahainongke.com/._index.html` 返回 200）。内容只是 macOS 元数据，风险低。本次上传已在第 6 节排除 `._*`；**已有的 168 个要不要清理待用户定**（清理属改线上）。
2. **screen 备份目录权限与惯例不一致**：IoT `/var/backups/huahai-screen-20261129/`、边缘 `/var/backups/huahai-screen-20261129`、`/var/backups/huahai-screendocs-20261129` 是 755、里面文件 644（以往同类目录是 700 / 600）。内容是 drop-in 清单、预检日志、systemd 原状包、网页副本，不含密钥。要不要改回 700 / 600 待用户定；本次备份按 700 / 600 做（第 2 节）。
3. 11-29 13:47–13:51 给本机演练取的全库备份 `/data/backups/huahai-insurer-rehearsal-20261129/`（`huahai_iot.dump` 869 MB 600、`roles.sql`、`SHA256SUMS`、`dump.exit=0`，目录 700 root）部署记录里没有登记，见第 12 节补记；演练完后保留还是删除待用户定（`roles.sql` 含角色定义）。

---

## 11. 占位汇总（已按服务器核查填好的写“已查实”）

| # | 内容 | 状态 | 出现位置 |
|---|---|---|---|
| 1 | 登录方式、以 `huahai_owner` 连库的方式 | 已查实：两跳 ssh；`docker exec -i huahai-iot-postgres-1 … psql -U huahai_owner … < 文件` | 写法约定 |
| 2 | 备份位置 | 已查实：库 `/data/backups/huahai-release-20261129-insurer/`（可用 62G）；副本 IoT / 边缘 `/var/backups/huahai-release-20261129-insurer/` | 1.2 第 5 条、第 2 节 |
| 3 | 运行单元清单 | 已查实：10 个（含 market-export、water-analysis，都在 screen 上）+ `quality-reports@` 模板 drop-in，无 @ 实例 | 1.2 第 1 条、4.1 |
| 4 | 上一版 drop-in 文件名与内容、新文件名 | 已查实：每个单元 z 数 +1，换 WorkingDirectory 与 api.env 两行 | 4.2 |
| 5 | 农事 nginx map（edge、relay）路径；DELETE 位置 | 已查实：单文件 map，粘进 `}` 前；DELETE 改两层 snippet 通用块 | 第 5 节、5.2 |
| 6 | 后台 nginx map（边缘、IoT）路径 | 已查实：单文件 map，粘进 `}` 前 | 第 5 节 |
| 7 | admin-web 静态目录 | 已查实：边缘 `/var/www/huahai-iot-admin/dist/api/` | 第 6 节 |
| 8 | 小程序生产 `config.js` | 已查实：从 `huahai-iot-miniapp-release-20261128/miniprogram/config.js` 拷，改版本号 | 7.1 |
| 9 | 小程序上传方式与账号 | 方式已查实（本机开发者工具 cli）；**用哪个微信账号：需用户提供 / 确认** | 7.3 |
| 10 | 走查用的测试手机号、测试塘 / 基地 | 塘已查实（测试1塘，但所在基地只有 1 口塘）；**测试手机号需用户提供；走查用哪个基地需用户确认** | 8.3 |
| 11 | 线上小程序开发版 / 体验版 / 线上版 | 开发版按部署记录是 `0.6.4-rc.20261129`（`0a99192`），**需用户在微信后台确认**；**体验版、线上版需用户在 mp.weixin.qq.com 版本管理页提供** | 1.2 第 6 条、7.2 |
| 12 | 上一版 release 目录结构 | 已查实：只有 slim 代码，root 644/755；安装包与 api.env 在 `/data/import/farm-20261107/release-…/`；venv 共用 `farm-20261107/.venv` | 1.3 |

---

## 12. 部署记录

上线时在本机部署记录 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-farm-current-ui-20261104/.local/field-deploy-20261107/阿里云部署.md` 末尾追加本次（格式照“2026-11-29 大屏方案 D …”那一条：代码 / release / 预检 / 切换 / 网页 / nginx / 小程序 / 待用户 / 回退）。时间按**服务器时间**写（已是 11-30）。至少记：

- `<REL_SHA>`、`release-slim.tgz` sha256、release 与 api.env 路径；1.2 各条核对输出；备份目录与 `database.dump.sha256`；
- 每个迁移的 rc 和 `contract` 输出、073 后指纹；
- 11 个新 drop-in 清单（`$V/dropins-insurer.txt`）、切换时刻、10 个单元状态；
- 两层 nginx 改动（插入位置、条数、`limit_except` 改的行）、探测结果；
- 网页新增资源数、新旧入口 js；小程序版本号、提交、标签、上传结果；
- 走查结果、8.9 删除脚本的 NOTICE 原文与删后核对；
- 回退命令（未执行）。

另外**补记一条**（这次是只读动作，用户授权过）：2026-11-29 13:47–13:51 CST 为本机演练从生产取了一份全库备份，`/data/backups/huahai-insurer-rehearsal-20261129/`（`huahai_iot.dump` 869,364,787 字节、权限 600；`roles.sql`；`SHA256SUMS`；`dump.exit=0`；目录 700 root），用于 `rehearsal-report.md` 的演练库 55859；不影响线上；保留与否待用户定（10.7 第 3 条）。
