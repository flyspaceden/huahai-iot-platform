# 2026-12-03 发布清单：五个品种病虫害知识库（荔枝、龙眼、圣女果、沉香、罗非鱼）

**状态：未发布。B1–B6 每一步改动生产前都要用户单独点头（见第 0 节）。**

依据：`docs/DEPLOYMENT.md` §15.3、`docs/plans/SPECIES_PEST_KNOWLEDGE_ACCEPTANCE_20261202.md` 第 6 节；做法照抄上一次 `docs/plans/RELEASE_20261129_INSURER_DOCS_RUNBOOK.md`（保险发布 A1–A7）和部署记录里 11-30 保险发布、12-02 大屏标题两节。几处说法不一致时以本清单为准。

| 部分 | 内容 |
|---|---|
| 线上现状 | 后端 `79ce5383ac64c1bb1809b16b384685f7b9d7376f`（`/opt/huahai-iot-releases/farm-20261129-insurer/platform`）；后台网页另含 `claude/screen-title-20261202` @`2ca7721`（入口 `index-DyD0qQzX.js` / `index-D5bdBPhK.css`）；小程序开发版 `0.6.5-rc.20261130`（`fe2b59b`） |
| 平台代码 | 集成分支 `claude/release-20261203-species` 的代码提交 **`59e7f8660c11ab735fdffb8f03559ab9e1bf1127`**（= `claude/species-knowledge` `0b02b35` + merge `2ca7721`）；本清单是其后一个只改 `docs/` 的提交，**不进安装包** |
| 与线上的差别 | 后端：`src/huahai_iot_admin/species_knowledge.py`（新）、`pathogen_guide.py`（+7 行）、`src/huahai_iot_farm/api.py`（+34 行，两条只读接口）、两份资料 `crop_pest_knowledge.json` / `tilapia_disease_knowledge.json`、62 个 webp（作物 48、罗非鱼 14，`data/pathogen_media/crop-*` / `tilapia-*`）。**`sql/`、`uv.lock`、`pyproject.toml` 与 `79ce538` 完全相同**：无迁移、共用 venv。`deploy/` 只有 `nginx-farm-route-map.conf.example` +2 行 |
| 小程序 | `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261203-species`，分支 `claude/mini-release-20261203-species` @`58512fc`（= `claude/mini-species-knowledge`，含线上开发版 `fe2b59b`）；版本号 **`0.6.6-rc.20261203`** |
| release 目录 | `/opt/huahai-iot-releases/farm-20261203-species/platform`（上一版 `farm-20261129-insurer`，回退目标，不要删） |
| 安装包与 api.env | `/data/import/farm-20261107/release-20261203-species/`（`release-slim.tgz`、`api.env`；上一版 `release-20261129-insurer/`） |
| systemd drop-in | 每个单元在上一版（`*-insurer-20261129.conf`）文件名前**再加一个 z**，后缀 `-species-20261203.conf`（见 B3） |
| 备份目录 | IoT 和边缘各一份 `/var/backups/huahai-release-20261203-species/`（目录 700、文件 600）。**无全库 dump**（理由见 B2） |

**本机准备结果（2026-12-02）**：

- 安装包 `release-slim.tgz`：`git archive --format=tar.gz 59e7f8660c11ab735fdffb8f03559ab9e1bf1127 deploy pyproject.toml README.md scripts sql src uv.lock`，9315477 字节，**sha256 `9dca4eb02ce57f8b488053ab3565a8bab7b7943b7188509d488a8ec78790516e`**（同一提交、同一命令重跑结果相同）；顶层只有 `README.md deploy pyproject.toml scripts sql src uv.lock`；含两份资料 JSON、48 个 `crop-*.webp`、14 个 `tilapia-*.webp`；`._*` / `__pycache__` / `.git` / `admin-web` / `.venv` 0 条。解包后用共用 venv 导入 + 五个品种开关关 / 开各组装一次 + 62 个登记图片文件都在，通过，不写 `__pycache__`。
- 测试：知识库相关 pytest 7 个文件 71 通过；`tests/admin/test_farm_deployment_assets.py` 29 通过 2 失败，**与线上 `79ce538` 上同样的 2 条、同样的断言**（`test_farm_map_covers_only_current_formal_method_paths`：`'day' == 'token'`；`test_farm_admin_proxy_adds_only_integrated_routes_and_preserves_legacy_map`：`version` 路径参数不是 uuid），不是本次引入；admin-web `npm ci` 后 vitest 8 个文件 165 通过（SpeciesKnowledge / PathogenKnowledge / PathogenDrugGuide / ScreenOverview* / ScreenWorkspace*），`npm run typecheck` 通过。
- 网页：`npm run build:api`（`VITE_ADMIN_MODE=api`，带 CSS 顺序与地图资源检查），入口 **`assets/index-Dlv4E8y_.js`**、css `index-D5bdBPhK.css`（不变），231 个文件，`._*` / `.DS_Store` 0；48 个 `crop-*` + 14 个 `tilapia-*` webp 都在 `assets/`；大屏 `ScreenWorkspace-CygSHl3Q.js` 里有“华海AI农业 · 指挥大屏”“华海AI农业 · 基地大屏目录”和两份资料版本 `2026.12.02-c1` / `2026.12.02-t1`。侧栏、登录页、浏览器标题仍是“华海AI农业物联网”——与线上 `2ca7721` 相同（12-02 只改了大屏两处标题）。
- 小程序：`config.js` 从 `huahai-iot-miniapp-release-20261129-insurer` 拷来，只改 `version`；`node --test tests/*.cjs` 407/407；`node scripts/verify.js` PASS（164 JS / 99 JSON / 52 路由 / 97 WXML / 103 WXSS）。

**写法约定**（同上一版）：

- **边缘 / 外网** `8.163.16.32`（后台网页静态文件、宝塔 nginx 的 edge 层）；**IoT / 内网** `172.17.228.115`（数据库容器、systemd 单元、nginx relay 层）。
- 登录：本机 `ssh -i ~/.ssh/aimaimai_deploy -o IdentitiesOnly=yes -o BatchMode=yes root@8.163.16.32`；边缘上 `ssh -i /etc/huahai-ops-ssh/id_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes huahai-ops@172.17.228.115`，再 `sudo -n` 拿 root。下文“IoT root shell”“边缘 root shell”即登录后的 root shell。
- 本机一条命令直达 IoT 的写法：

  ```bash
  EDGE='ssh -i ~/.ssh/aimaimai_deploy -o IdentitiesOnly=yes -o BatchMode=yes root@8.163.16.32'
  INNER='ssh -i /etc/huahai-ops-ssh/id_ed25519 -o IdentitiesOnly=yes -o BatchMode=yes huahai-ops@172.17.228.115'
  # 例：$EDGE "$INNER sudo -n cat /opt/huahai-iot-releases/farm-20261129-insurer/platform/RELEASE-SHA.txt"
  ```

- IoT root shell 里先定义（数据库在容器 `huahai-iot-postgres-1`，密码从容器的 `POSTGRES_PASSWORD_FILE` 读，命令里不出现密码）：

  ```bash
  R=/opt/huahai-iot-releases/farm-20261203-species/platform
  I=/data/import/farm-20261107/release-20261203-species
  OLD_R=/opt/huahai-iot-releases/farm-20261129-insurer/platform
  OLD_I=/data/import/farm-20261107/release-20261129-insurer
  V=/var/backups/huahai-release-20261203-species
  UNITS="huahai-iot-admin huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis"
  PG() { docker exec -i -e PGOPTIONS="${PGOPTS:-}" huahai-iot-postgres-1 sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec psql -X -U huahai_owner -d huahai_iot -v ON_ERROR_STOP=1 "$@"' psql "$@"; }
  q()        { PG -Atc "$1"; }
  contract() { q "SELECT farm._history_contract_ok(), farm._history_contract_hash()"; }
  units()    { for u in $UNITS; do pid=$(systemctl show -p MainPID --value "$u"); \
                 echo "$u $(systemctl is-active $u) restarts=$(systemctl show -p NRestarts --value $u) $(readlink /proc/$pid/cwd) $(tr '\0' '\n' < /proc/$pid/environ 2>/dev/null | grep ^PYTHONPATH=)"; done; }
  ORG0=00000000-0000-0000-0000-000000000000   # 探测用的假公司编号，不对应任何数据
  ```

- 时间一律按**服务器时间**记进部署记录。命令和报告里不写密码、密钥、手机号、姓名。
- 禁止 `git stash`、`git push`；本清单只在本机提交。

---

## 0. 需要用户逐项授权的动作

一项一问，前一项做完、判据通过后再问下一项。

| # | 动作 | 改不改生产 |
|---|---|---|
| B0 | 上线当天只读核对（线上没人动过、依赖已就位） | 只读 |
| B1 | 上传安装包、建 release 目录与新 `api.env`（只放文件，不启用） | 只加文件 |
| B2 | 备份（drop-in、单元现状、两层 nginx、网页 index） | 只加备份 |
| B3 | 换后端：10 个单元加 drop-in、重启 | **是** |
| B4 | 农事 nginx 两层（relay + edge）各加 2 行、reload | **是** |
| B5 | 后台网页增量上传、最后换 `index.html` | **是** |
| B6 | 小程序上传开发版 `0.6.6-rc.20261203`（**不设体验版、不提审**） | 开发版 |
| B7 | 冒烟检查 | 只读 |
| R | 任何一步的回退 | 见各步 |

顺序依据（§15.3 第 6 条）：后端先上 → nginx 放行 → 网页 → 小程序。新小程序遇到旧后端（`/knowledge/species` 404）时不显示品种选择；大屏的资料打在网页包里、不调新接口，所以网页与后端谁先谁后都不会坏，只是按惯例放在后端之后。

---

## B0. 上线当天只读核对

IoT root shell：

```bash
cat $OLD_R/RELEASE-SHA.txt                       # 期望 79ce5383ac64c1bb1809b16b384685f7b9d7376f
ls -lt /opt/huahai-iot-releases/ | head -5       # 最新应是 farm-20261129-insurer
ls -d /opt/huahai-iot-releases/*species* /data/import/farm-20261107/*species* 2>/dev/null   # 期望无输出
units                                            # 10 个都 active，cwd 与 PYTHONPATH 都在 farm-20261129-insurer
systemctl list-units --all 'huahai-farm-*@*' --no-legend   # 期望无输出（没有 @ 实例在跑）
for n in $UNITS huahai-farm-quality-reports@; do echo "$n $(ls /etc/systemd/system/$n.service.d/*-insurer-20261129.conf 2>/dev/null | wc -l)"; done
# 期望 11 行都是 1（每个目录恰好一份上一版 drop-in）
find /etc/systemd/system /etc/nginx /data/import/farm-20261107 -newermt '2026-11-30 13:10' 2>/dev/null | head   # 期望无输出
contract                                         # 期望 t|39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1，记下
q "SELECT to_regprocedure('farm.pathogen_drug_detail_enabled()') IS NOT NULL"   # 期望 t（依赖：迁移 047，11-29 已执行）
grep -c 'knowledge/pathogen-media/' /etc/nginx/conf.d/02-huahai-farm-route-map.conf   # 期望 1（依赖：病原图片路由已放行）
grep -c 'knowledge/species' /etc/nginx/conf.d/02-huahai-farm-route-map.conf          # 期望 0
df -h /data / /opt
```

边缘 root shell：

```bash
grep -o 'assets/index-[^"]*\.\(js\|css\)' /var/www/huahai-iot-admin/dist/api/index.html   # 期望 index-DyD0qQzX.js、index-D5bdBPhK.css（12-02 标题版）
G=/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf
grep -c 'knowledge/pathogen-media/' $G           # 期望 1
grep -c 'knowledge/species' $G                   # 期望 0
find /www/server/panel/vhost/nginx /etc/nginx/snippets /var/www/huahai-iot-admin/dist/api -maxdepth 1 -newermt '2026-12-02 23:59' | head   # 期望无输出
ls -d /var/backups/*species* 2>/dev/null        # 期望无输出
df -h /
```

判据：上面每条都符合期望（两条 `find` 若有输出，先看是什么：与发版无关的日志 / 运行时文件可继续，systemd drop-in、nginx 配置、release、网页入口变了就停）。**不符就停**：线上在 `79ce538` / `2ca7721` 之后有人发过版（要先把那个提交合进集成分支、重跑测试、重新打包），或依赖不在。`units` 的输出原样存进部署记录（B2 再存一份文件）。
本机：

```bash
cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-release-20261203-species
git status --short                                   # 必须为空
git log --oneline -1 59e7f8660c11ab735fdffb8f03559ab9e1bf1127 && git diff --stat 59e7f86 HEAD   # HEAD 相对 59e7f86 只应有 docs/
```

---

## B1. 上传安装包、建 release 目录（只放文件，不启用）

1. 本机打包（安装包也已在准备目录 `/private/tmp/claude-501/-Users-jamesheden--claude-spares-spare-NgP3oW/4f2f1632-592c-4b1f-922f-ebdabd53b7a9/scratchpad/release-20261203-species/release-slim.tgz`，scratchpad 可能被清；重打一份结果相同）：

   ```bash
   cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-release-20261203-species
   PKG=/tmp/release-20261203-species-slim.tgz
   git archive --format=tar.gz -o "$PKG" 59e7f8660c11ab735fdffb8f03559ab9e1bf1127 deploy pyproject.toml README.md scripts sql src uv.lock
   shasum -a 256 "$PKG"        # 期望 9dca4eb02ce57f8b488053ab3565a8bab7b7943b7188509d488a8ec78790516e
   ```

   不一致就停（本机 git 版本变了也会导致不同——那就以新哈希为准，但要在部署记录写明并核对包内文件清单）。
2. 上传（经两跳 ssh 的标准输入流式写入，先 `.part` 再改名；上一版 7 MB 也是整包上传、没分片）：

   ```bash
   $EDGE "$INNER sudo -n install -d -m 755 -o root -g root /data/import/farm-20261107/release-20261203-species"
   $EDGE "$INNER sudo -n tee /data/import/farm-20261107/release-20261203-species/release-slim.tgz.part" < "$PKG" > /dev/null
   $EDGE "$INNER sudo -n sh -c 'cd /data/import/farm-20261107/release-20261203-species && mv release-slim.tgz.part release-slim.tgz && chmod 644 release-slim.tgz && sha256sum release-slim.tgz'"
   # 期望 9dca4eb0…516e，与本机一致
   ```

3. IoT root shell：

   ```bash
   test ! -e /opt/huahai-iot-releases/farm-20261203-species && echo new-ok || echo '目录已存在，停'   # 必须是 new-ok，否则不往下执行
   install -d -m 755 -o root -g root /opt/huahai-iot-releases/farm-20261203-species "$R"
   tar -xzf "$I/release-slim.tgz" -C "$R" --no-same-owner
   echo '59e7f8660c11ab735fdffb8f03559ab9e1bf1127' > "$R/RELEASE-SHA.txt"
   chown -R root:root "$R"; find "$R" -type d -exec chmod 755 {} +; find "$R" -type f -exec chmod 644 {} +
   # 新 api.env：上一版只有一个 PYTHONPATH= 键，只换 release 目录名
   sed 's#/farm-20261129-insurer/#/farm-20261203-species/#g' "$OLD_I/api.env" > "$I/api.env"
   chown root:root "$I/api.env"; chmod 644 "$I/api.env"
   diff "$OLD_I/api.env" "$I/api.env"                # 只应目录名不同
   grep -c 20261129-insurer "$I/api.env"             # 期望 0
   ```

4. 判据：

   ```bash
   cat "$R/RELEASE-SHA.txt"                                       # 59e7f866…1127
   ls "$R"                                                        # README.md RELEASE-SHA.txt deploy pyproject.toml scripts sql src uv.lock
   find "$R" ! -user root | wc -l                                 # 0
   find "$R" -name '__pycache__' -o -name '._*' | wc -l           # 0
   ls "$R"/src/huahai_iot_admin/data/crop_pest_knowledge.json "$R"/src/huahai_iot_admin/data/tilapia_disease_knowledge.json
   ls "$R"/src/huahai_iot_admin/data/pathogen_media/ | grep -c '^crop-.*\.webp$'      # 48
   ls "$R"/src/huahai_iot_admin/data/pathogen_media/ | grep -c '^tilapia-.*\.webp$'   # 14
   diff <(cd "$OLD_R" && find sql -type f | sort | xargs sha256sum) <(cd "$R" && find sql -type f | sort | xargs sha256sum) && echo sql-same   # 期望 sql-same
   cmp "$OLD_R/uv.lock" "$R/uv.lock" && cmp "$OLD_R/pyproject.toml" "$R/pyproject.toml" && echo venv-same           # 期望 venv-same
   ```

5. 预检（不连库、不启动服务，`env -i` 不给任何连接配置，`-B` 不写 `__pycache__`；只验证共用 venv 能导入新代码、资料能组装、图片齐全）：

   ```bash
   env -i PYTHONPATH="$R/src" /opt/huahai-iot-releases/farm-20261107/.venv/bin/python -B -c '
   import huahai_iot_admin.production, huahai_iot_farm.runtime_tasks, huahai_iot_farm.market_export, huahai_iot_farm.water_analysis
   import huahai_iot_admin.species_knowledge as sk
   from pathlib import Path
   assert sk.__file__.startswith("/opt/huahai-iot-releases/farm-20261203-species/"), sk.__file__
   for k in ("tilapia", "lychee", "longan", "cherry_tomato", "agarwood"):
       sk.build(k, False); sk.build(k, True)
   media = Path(sk.__file__).parent / "data" / "pathogen_media"
   missing = [n for n in sk.media_names() if not (media / n).exists()]
   assert not missing, missing
   print("SPECIES_PREFLIGHT_OK", [s["key"] for s in sk.species_list()], len(sk.media_names()))'
   find "$R" -name '__pycache__' | wc -l          # 仍是 0
   ```

   判据：打印 `SPECIES_PREFLIGHT_OK ['fish', 'tilapia', 'lychee', 'longan', 'cherry_tomato', 'agarwood'] 62`（本机同样命令的结果）。

失败处理：哈希不一致 → 删掉 `.part` / 包重传；导入或组装报错 → 停，不进 B2，报告用户。
回退：`rm -r /opt/huahai-iot-releases/farm-20261203-species /data/import/farm-20261107/release-20261203-species`（只有新文件，不影响线上）。

---

## B2. 备份

**不做全库 dump**：本次没有迁移，新代码对数据库只做原有的读（两条新接口只读 `iot.knowledge.read` 权限和 15.2 的开关，资料来自 release 目录里的文件），不写任何表、不改结构；回退只是换回旧 release，数据库不需要恢复。上一次全库备份（11-30 12:04，`/data/backups/huahai-release-20261129-insurer/database.dump`）仍在。用 B0 / B7 的 `contract` 前后对照证明库结构契约没变。

IoT root shell：

```bash
umask 077; install -d -m 700 "$V"
find /etc/systemd/system -path '*huahai*' -name '*.conf' | sort > "$V/dropins-before.txt"
tar -czf "$V/systemd-before.tgz" /etc/systemd/system/huahai-*
units > "$V/units-before.txt"
contract > "$V/contract-before.txt"
cp -p /etc/nginx/conf.d/02-huahai-farm-route-map.conf /etc/nginx/snippets/huahai-farm-relay.locations.conf "$V/"
chmod 600 "$V"/*
ls -l "$V"
```

边缘 root shell：

```bash
V=/var/backups/huahai-release-20261203-species
umask 077; install -d -m 700 "$V"
cp -p /www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf "$V/"
cp -p /var/www/huahai-iot-admin/dist/api/index.html "$V/web-index.before.html"
tar -czf "$V/web-dist-before.tgz" -C /var/www/huahai-iot-admin/dist api      # 照 11-30 A6，约 80 MB
chmod 600 "$V"/*
grep -o 'assets/index-[^"]*\.js' "$V/web-index.before.html"                  # index-DyD0qQzX.js
df -h /
```

判据：IoT `dropins-before.txt`、`systemd-before.tgz`、`units-before.txt`（10 行，全在 farm-20261129-insurer）、`contract-before.txt`、两份 nginx 副本都在；边缘 globals 副本、`web-index.before.html`、`web-dist-before.tgz` 都在；目录 700、文件 600。边缘 `/` 偏满（11-30 时可用 17G），放不下就跳过 `web-dist-before.tgz`（回退只需要 `web-index.before.html`），在部署记录写明。
失败处理：磁盘满、权限错 → 停，不往下走。
回退：无需（只多了备份文件）。

---

## B3. 换后端（API + 全部 farm worker，10 个单元 + 1 个模板 drop-in）

IoT root shell。

### B3.1 单元清单（照现场，B0 已核）

本次只有 API 代码变了（farm 接口在 `huahai-iot-admin` 进程里），worker 代码与 `79ce538` 相同；但照以往惯例，**全部单元保持同一 release**，10 个一起切，顺序照上一版：

| 顺序 | 单元 | 上一版 drop-in（z 个数） | 本次新文件名（z 个数） |
|---|---|---|---|
| 1 | `huahai-iot-admin.service` | z×136 `-insurer-20261129.conf` | z×137 `-species-20261203.conf` |
| 2 | `huahai-farm-evaluate.service` | z×18 | z×19 |
| 3 | `huahai-farm-notifications.service` | z×18 | z×19 |
| 4 | `huahai-farm-quality-reports.service` | z×18 | z×19 |
| 5 | `huahai-farm-weather.service` | z×18 | z×19 |
| 6 | `huahai-farm-lab-documents.service` | z×18 | z×19 |
| 7 | `huahai-farm-pond-map.service` | z×133 | z×134 |
| 8 | `huahai-farm-koi-routine.service` | `zzzz-insurer-20261129.conf`（4） | `zzzzz-species-20261203.conf`（5） |
| 9 | `huahai-farm-market-export.service` | `zzz-insurer-20261129.conf`（3） | `zzzz-species-20261203.conf`（4） |
| 10 | `huahai-farm-water-analysis.service` | `zz-insurer-20261129.conf`（2） | `zzz-species-20261203.conf`（3） |
| — | `huahai-farm-quality-reports@.service.d`（模板，无实例） | z×18 | z×19（只加 drop-in、不启动） |

`huahai-farm-lab-documents@`、`huahai-farm-weather@` 以往就没有 drop-in，本次不加。不在本 release 上的单元（channel-worker、farm-source、mqtt-ingest、lab-egress、history-indexer、`/opt/huahai-iot-platform` 上的 huahai-iot、tcp-pilot 等）不动。`farm-20261128-market` 目录不要删（market-export 单元文件本身仍指它，被 drop-in 覆盖）。

### B3.2 写 drop-in

上一版 drop-in 只有 `WorkingDirectory=` 和 `EnvironmentFile=` 两行（water-analysis 那份多一段 `[Unit] Description=`），两处都要换：

```bash
cd /etc/systemd/system
: > "$V/dropins-species.txt"
for n in $UNITS huahai-farm-quality-reports@; do
  d="/etc/systemd/system/$n.service.d"
  src=$(ls "$d"/*-insurer-20261129.conf) || { echo "缺 $d 的 insurer drop-in，停"; break; }
  [ "$(echo "$src" | wc -l)" = 1 ] || { echo "$d 不止一份 insurer drop-in，停"; break; }
  dst="$d/z$(basename "$src" | sed 's/-insurer-20261129\.conf$/-species-20261203.conf/')"   # 在上一版文件名前多加一个 z
  sed -e 's#/opt/huahai-iot-releases/farm-20261129-insurer/platform#/opt/huahai-iot-releases/farm-20261203-species/platform#' \
      -e 's#/data/import/farm-20261107/release-20261129-insurer/api.env#/data/import/farm-20261107/release-20261203-species/api.env#' \
      "$src" > "$dst"
  chown root:root "$dst"; chmod 644 "$dst"
  echo "$n changed=$(diff "$src" "$dst" | grep -c '^>') insurer=$(grep -c 20261129-insurer "$dst") last=$([ "$(ls "$d" | tail -1)" = "$(basename "$dst")" ] && echo yes || echo NO)"
  echo "$dst" >> "$V/dropins-species.txt"
done
wc -l < "$V/dropins-species.txt"                     # 期望 11
for f in $(cat "$V/dropins-species.txt"); do b=$(basename "$f"); echo "$(dirname "$f" | xargs basename) z=$(expr "$b" : 'z*')"; done
```

判据：11 行都是 `changed=2 insurer=0 last=yes`；z 数与 B3.1 表一致（admin 137；evaluate / notifications / quality-reports / weather / lab-documents / quality-reports@ 19；pond-map 134；koi-routine 5；market-export 4；water-analysis 3）。有 `NO` 或缺文件就停：`xargs rm -v < "$V/dropins-species.txt"`，不 daemon-reload，报告用户。

### B3.3 重启并核对

```bash
# 切换前：本机直连 API，新路由此时应是 404（旧代码）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/api/iot/farm/v1/organizations/$ORG0/knowledge/species   # 404
systemctl daemon-reload
for u in $UNITS; do systemctl show -p WorkingDirectory --value "$u"; done | sort | uniq -c   # 期望 10 个都是 farm-20261203-species（重启前配置已生效）
T0=$(date '+%F %T'); echo "restart $T0"
systemctl restart huahai-iot-admin
systemctl restart huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather \
                  huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis
sleep 15; units
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/healthz                                                     # 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/api/iot/farm/v1/organizations/$ORG0/knowledge/species        # 401（新路由在，未登录）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/api/iot/farm/v1/organizations/$ORG0/knowledge/species/lychee # 401
journalctl -u huahai-iot-admin -u 'huahai-farm-*' --since "$T0" | grep -E 'CONTRACT_REQUIRED|MIGRATION_REQUIRED|Traceback|KNOWLEDGE_UNAVAILABLE' | head
systemctl --failed --no-legend | grep huahai                                       # 期望无输出
pgrep -fc 'runtime_tasks.*--task evaluate'                                         # 期望 1（新旧评价器不能同时跑）
systemctl is-active huahai-history-indexer                                         # active（本次不动它）
units > "$V/units-after.txt"; chmod 600 "$V/units-after.txt"
```

判据：

- 10 个单元 `active`、`restarts` 与 B0 相同（不涨）、cwd 和 PYTHONPATH 都在 `farm-20261203-species`；
- healthz 200；新路由直连 401（**不是 404**）；
- `journalctl` 没有 `*_CONTRACT_REQUIRED`、`*_MIGRATION_REQUIRED`、`Traceback`、`KNOWLEDGE_UNAVAILABLE`；`--failed` 无 huahai。

失败处理：任何单元起不来或反复重启（`Restart=on-failure`，5 秒一次崩溃循环；evaluate / notifications 停摆 = 塘口预警不产生、不发出）→ **立刻回退本步**，再查原因。新路由 404 但单元都正常 → 先看 `cat /proc/$(systemctl show -p MainPID --value huahai-iot-admin)/cwd/RELEASE-SHA.txt`，不对就回退。
回退：

```bash
xargs rm -v < "$V/dropins-species.txt"            # 删 11 个新 drop-in，上一版 insurer drop-in 一直保留着
systemctl daemon-reload
systemctl restart huahai-iot-admin
systemctl restart huahai-farm-evaluate huahai-farm-notifications huahai-farm-quality-reports huahai-farm-weather \
                  huahai-farm-lab-documents huahai-farm-pond-map huahai-farm-koi-routine huahai-farm-market-export huahai-farm-water-analysis
units      # cwd 全部回到 farm-20261129-insurer，与 $V/units-before.txt 一致
```

B4 已做时 nginx 两行留着无害（旧代码对这两条路径返回 404）。

---

## B4. 农事 nginx 两层各加 2 行

只动农事 farm map（`$huahai_farm_route_allowed`，每份文件里的**第一个** map），不动 `$huahai_farm_admin_route_allowed`、后台 admin map、`limit_except`、locations。两条都是 GET，通用 `/api/iot/farm/v1/` 块的 `limit_except` 已含 GET。图片沿用已有的 `knowledge/pathogen-media/` 那行（文件名 `crop-*` / `tilapia-*` 都符合 `[a-z0-9-]{1,64}[.]webp`），不另加。

要加的 2 行（与 `deploy/farm/nginx-farm-route-map.conf.example` 第 88–89 行逐字相同），插在两层各自 `knowledge/pathogen-media/` 那一行**之后**。两台机器上各写一份到 `$V/species-routes.conf`：

```bash
cat > "$V/species-routes.conf" <<'EOF'
    "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/knowledge/species$" 1;
    "~^GET:/api/iot/farm/v1/organizations/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/knowledge/species/[a-z_]{1,32}$" 1;
EOF
chmod 600 "$V/species-routes.conf"; wc -l < "$V/species-routes.conf"     # 2
```

改之前（本机，B3 已完成时）先探一次，作为对照：

```bash
B=https://iot-admin.huahainongke.com/api/iot/farm/v1/organizations/00000000-0000-0000-0000-000000000000/knowledge
curl -s -o /dev/null -w '%{http_code} %{content_type}\n' $B/species          # 期望 404 text/html（nginx 拦）
```

### B4.1 relay 层（IoT root shell）

```bash
F=/etc/nginx/conf.d/02-huahai-farm-route-map.conf
grep -c 'knowledge/species' "$F"                                   # 0
L=$(grep -n 'knowledge/pathogen-media/' "$F" | cut -d: -f1); echo "$L"   # 只应一个行号
awk -v l="$L" '/^map /{m=$0} NR==l{print m; exit}' "$F"           # 期望 map "$request_method:$uri" $huahai_farm_route_allowed {
sed -i "${L}r $V/species-routes.conf" "$F"
sed -n "$((L-1)),$((L+3))p" "$F"                                   # pathogen-media 行后紧跟两条 species
grep -c 'knowledge/species' "$F"                                   # 2
diff "$V/02-huahai-farm-route-map.conf" "$F"                        # 只应 2 行 >
nginx -t && nginx -s reload
```

### B4.2 edge 层（边缘 root shell，宝塔 nginx）

```bash
F=/www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf
grep -c 'knowledge/species' "$F"                                   # 0
L=$(grep -n 'knowledge/pathogen-media/' "$F" | cut -d: -f1); echo "$L"   # 只应一个行号
awk -v l="$L" '/^map /{m=$0} NR==l{print m; exit}' "$F"           # 期望 map "$request_method:$uri" $huahai_farm_route_allowed {
sed -i "${L}r $V/species-routes.conf" "$F"
sed -n "$((L-1)),$((L+3))p" "$F"
grep -c 'knowledge/species' "$F"                                   # 2
diff "$V/01-huahai-iot-admin-globals.conf" "$F"                     # 只应 2 行 >
/www/server/nginx/sbin/nginx -c /www/server/nginx/conf/nginx.conf -t && /www/server/nginx/sbin/nginx -c /www/server/nginx/conf/nginx.conf -s reload
```

`grep` 得到的不是恰好一个行号、或 `awk` 打出的不是 farm map 那一行 → 不插，停下看现场。

### B4.3 判据（两层都改完后，本机公网探测，不带 Cookie）

```bash
B=https://iot-admin.huahainongke.com/api/iot/farm/v1/organizations/00000000-0000-0000-0000-000000000000/knowledge
for p in species species/lychee species/agarwood; do printf '%-18s ' "$p"; curl -s -o /dev/null -w '%{http_code} %{content_type}\n' "$B/$p"; done
printf '%-18s ' '(knowledge)';       curl -s -o /dev/null -w '%{http_code} %{content_type}\n' "$B"                      # 原有接口
curl -s "$B/species" | head -c 200; echo                                    # 后端 JSON，含 AUTH_SESSION_REQUIRED
printf '%-18s ' 'species/Lychee';    curl -s -o /dev/null -w '%{http_code} %{content_type}\n' "$B/species/Lychee"      # 未登记写法
printf '%-18s ' 'species/x/y';       curl -s -o /dev/null -w '%{http_code} %{content_type}\n' "$B/species/x/y"
printf '%-18s ' 'POST species';      curl -s -o /dev/null -w '%{http_code} %{content_type}\n' -X POST "$B/species"
```

判据：`species`、`species/lychee`、`species/agarwood` 都是 **401 application/json（后端返回）**，**不能是 404**（404 = 某一层没加或放错 map；只加一层时小程序选品种会被另一层拦掉）；原有 `/knowledge` 仍 401；`species/Lychee`、`species/x/y`、`POST species` 仍是 nginx 404（text/html）。
失败处理：`nginx -t` 失败 → 不 reload，`cp -p "$V/<副本>" "$F"` 拷回。探测仍 404 → 两层分别 `grep -n 'knowledge/species'` 看是否进了 farm map、是否 reload 了。
回退（每层）：

```bash
cp -p "$V/02-huahai-farm-route-map.conf" /etc/nginx/conf.d/02-huahai-farm-route-map.conf && nginx -t && nginx -s reload             # IoT
cp -p "$V/01-huahai-iot-admin-globals.conf" /www/server/panel/vhost/nginx/01-huahai-iot-admin-globals.conf && \
  /www/server/nginx/sbin/nginx -c /www/server/nginx/conf/nginx.conf -t && /www/server/nginx/sbin/nginx -c /www/server/nginx/conf/nginx.conf -s reload   # 边缘
```

（拷回前确认 B4 之后两份文件没被别人改过：`diff` 只应是本次 2 行；有别的差别就改用 `sed -i '/knowledge\/species/d'` 只删这 2 行。）

---

## B5. 后台网页（增量上传，最后换 index.html）

静态目录：边缘 `/var/www/huahai-iot-admin/dist/api/`。

1. 本机干净构建（与 12-02 准备时同一份源码，入口名应相同）：

   ```bash
   cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-release-20261203-species/admin-web
   git -C .. status --short                     # 空
   npm ci
   npm run typecheck
   rm -rf dist/api && npm run build:api         # VITE_ADMIN_MODE=api；带 CSS 顺序、地图资源检查；不要用 demo
   grep -o 'assets/index-[^"]*\.\(js\|css\)' dist/api/index.html   # 期望 index-Dlv4E8y_.js、index-D5bdBPhK.css
   find dist/api -name '._*' -o -name '.DS_Store' | wc -l            # 0
   ls dist/api/assets | grep -cE '^crop-.*\.webp$'; ls dist/api/assets | grep -cE '^tilapia-.*\.webp$'   # 48、14
   grep -l '华海AI农业 · 指挥大屏' dist/api/assets/ScreenWorkspace-*.js   # 有输出（12-02 标题仍在）
   ```

   入口名与 `index-Dlv4E8y_.js` 不同：不阻塞，但先查原因（源码或依赖变了），以新名为准写进部署记录。准备目录另存了一份构建产物 `web-dist-api.tgz`（sha256 `57a1d8806861b9c169caada3ffd0533f200b7c62dfdeb26b5a691ebe26d593c4`），仅供对照。
2. 增量上传：**不覆盖、不删旧的带 hash 文件，先不传 `index.html`，排除 `._*`**：

   ```bash
   export COPYFILE_DISABLE=1
   rsync -av --ignore-existing --exclude index.html --exclude '._*' --exclude '.DS_Store' \
     -e 'ssh -i ~/.ssh/aimaimai_deploy -o IdentitiesOnly=yes' dist/api/ root@8.163.16.32:/var/www/huahai-iot-admin/dist/api/
   ```

   边缘 root shell：

   ```bash
   W=/var/www/huahai-iot-admin/dist/api
   chown -R root:root "$W"                                          # rsync 会带本机属主，改回（11-30 A6 同样处理）
   find "$W" -newer "$V/web-index.before.html" -type f | wc -l      # 本次新增文件数，记下
   find "$W" -name '._*' | wc -l                                    # 0
   ls "$W"/assets/index-Dlv4E8y_.js "$W"/assets/ScreenWorkspace-CygSHl3Q.js
   ```

3. 最后一步换 `index.html`（先传 `.new` 再原子改名）：

   ```bash
   rsync -av -e 'ssh -i ~/.ssh/aimaimai_deploy -o IdentitiesOnly=yes' dist/api/index.html root@8.163.16.32:/var/www/huahai-iot-admin/dist/api/index.html.new
   $EDGE 'cd /var/www/huahai-iot-admin/dist/api && chown root:root index.html.new && chmod 644 index.html.new && mv index.html.new index.html && grep -o "assets/index-[^\"]*\.js" index.html'
   ```

4. 判据（本机公网）：

   ```bash
   S=https://iot-admin.huahainongke.com
   curl -s $S/ | grep -o 'assets/index-[^"]*\.\(js\|css\)'                                    # index-Dlv4E8y_.js、index-D5bdBPhK.css
   for a in index-Dlv4E8y_.js index-D5bdBPhK.css index-DyD0qQzX.js ScreenWorkspace-CygSHl3Q.js \
            crop-agarwood-heortia-vitessoides-1-BcyeY6XT.webp; do printf '%-50s ' $a; curl -s -o /dev/null -w '%{http_code}\n' $S/assets/$a; done
   # 全部 200（index-DyD0qQzX.js 是旧入口，保留给还开着的旧标签页）
   curl -s $S/assets/ScreenWorkspace-CygSHl3Q.js | grep -c '华海AI农业 · 指挥大屏'                # ≥1
   ```

   浏览器强制刷新后：大屏知识库能选“鱼类通用 / 罗非鱼 / 荔枝 / 龙眼 / 圣女果 / 沉香”（需登录，交用户或在 B7 看）。
失败处理：上传中断 → 重跑 rsync（`--ignore-existing` 可重复）；index 换后页面白屏 → 立即回退。
回退（边缘）：

```bash
cp /var/backups/huahai-release-20261203-species/web-index.before.html /var/www/huahai-iot-admin/dist/api/index.html   # 旧 hash 资源都在，直接生效
chown root:root /var/www/huahai-iot-admin/dist/api/index.html; chmod 644 /var/www/huahai-iot-admin/dist/api/index.html
```

新增的 hash 文件留着无害；整目录可从 `web-dist-before.tgz` 恢复。

---

## B6. 小程序上传开发版 `0.6.6-rc.20261203`（不设体验版、不提审）

**在 B3–B5 都通过之后再做。**

```bash
cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261203-species
git status --short && git rev-parse --short HEAD            # 期望空、58512fc
git merge-base --is-ancestor fe2b59b HEAD && echo contains-0.6.5   # 线上开发版已包含
cat miniprogram/config.js
# 期望 {"apiBaseUrl": "https://iot-admin.huahainongke.com/api/iot/farm/v1", "localTest": false, "alertDrillRunId": "", "version": "0.6.6-rc.20261203"}
git check-ignore -q miniprogram/config.js && echo ignored   # config.js 不提交
node --test tests/*.cjs 2>&1 | grep -E '^ℹ (tests|pass|fail)'     # 407 / 407 / 0
node scripts/verify.js                                            # PASS: 164 JavaScript syntax, 99 JSON, 52 routes, …
git tag v0.6.6-rc.20261203 58512fc                                # 照以往，只打本地标签，不推送
/Applications/wechatwebdevtools.app/Contents/MacOS/cli upload \
  --project /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261203-species \
  -v '0.6.6-rc.20261203' -d '五个品种病虫害知识库（荔枝、龙眼、圣女果、沉香、罗非鱼）'
```

判据：cli 输出 `✔ upload`，记下它打印的总包 / 主包大小（11-30 那次总包 1.9 MB；微信要求主包 ≤ 2 MB，报超限就停）；用户在 mp.weixin.qq.com“版本管理”看到开发版 `0.6.6-rc.20261203`。
**不设体验版、不提审**（用户另行决定）。
失败处理：cli 报未登录 / 无权限 → 停，请用户在开发者工具里登录有上传权限的微信号后重试；包超限 → 停，报告。
回退：开发版不对外，无需回退；需要时从 `huahai-iot-miniapp-release-20261129-insurer`（`fe2b59b`）重新上传 `0.6.5-rc.20261130`。体验版本次没动，仍是用户原来设的那个。

---

## B7. 冒烟检查（只读）

IoT root shell：

```bash
units                                                         # 10 个 active、cwd/PYTHONPATH 在 farm-20261203-species、restarts 未涨
diff <(cut -d' ' -f1,2,3 "$V/units-after.txt") <(units | cut -d' ' -f1,2,3) && echo stable    # 期望 stable
contract                                                      # 与 $V/contract-before.txt 相同：t|39d7a31c…f8b1
systemctl is-active huahai-history-indexer                    # active
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/healthz   # 200
journalctl -u huahai-iot-admin --since "$T0" | grep -cE 'HTTP/1\.[01]" 5[0-9]{2}'   # 期望 0（5xx 个数）
journalctl -u huahai-iot-admin -u 'huahai-farm-*' --since "$T0" | grep -cE 'Traceback|KNOWLEDGE_UNAVAILABLE'       # 期望 0
systemctl --failed --no-legend | grep huahai                  # 无输出
```

本机：B4.3 的探测再跑一遍（结果相同）；B5 第 4 条再跑一遍。

需登录（交用户，或用户在旁时执行人在浏览器 / 开发者工具里看）：

1. **大屏知识库**：能切“鱼类通用 / 罗非鱼 / 荔枝 / 龙眼 / 圣女果 / 沉香”；作物档案、罗非鱼档案图片能看（缩略图、大图）；禁限用清单按品种过滤并显示原文范围；选作物 / 罗非鱼时顶部说明是按品种的那句并显示该品种资料版本（`2026.12.02-c1` / `2026.12.02-t1`）；沉香“林木”登记药名下有常显提醒；**页面上不显示用量、施药方法、安全间隔期、休药期**；“鱼类通用”与上线前一样；大屏标题仍是“华海AI农业 · 指挥大屏”。
2. **小程序开发版 0.6.6-rc.20261203**（真机或开发者工具，正式后台域名）：知识页有品种选择；作物、罗非鱼详情页能打开，图片能滑动、预览；平台“详细用药”开关**关**（默认）时不出现剂量类字段，沉香提醒仍显示；原有鱼类病原、锦鲤病害页照旧。
3. 原有功能：保险大屏 / 资料分类 / 指挥大屏增氧建议、AI 水质分析照旧（本次未改这些代码，只看一眼不报错）。

判据：上面只读检查全部符合；需登录项由用户确认后在部署记录里打勾，未看的列为“待用户”。
失败处理：只读项异常 → 按出问题的那一层回退（顺序见下）；需登录项异常但接口正常 → 记录，先不回退，报告用户。

---

## 回退总顺序

**小程序（不用动）→ 网页（B5 回退）→ 代码（B3 回退）→ nginx（B4 回退，可不回：旧代码对新路径返回 404，留着无害）。** 无数据库动作、无数据要清理。release 目录 `farm-20261203-species` 和 `release-20261203-species/` 回退后留着不删（无害），确认不再需要时再删。

## 部署记录

每步做完在本机 `/Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-farm-current-ui-20261104/.local/field-deploy-20261107/阿里云部署.md` 末尾追加（格式照“2026-11-30 保险发布 A1–A7”），时间按服务器时间。至少记：代码提交 `59e7f86…`、安装包 sha256、release 与 api.env 路径、B0 核对输出、备份目录、11 个新 drop-in 清单（`$V/dropins-species.txt`）与重启时刻、单元状态、两层 nginx 插入位置（行号）与探测结果、网页新增文件数与新旧入口、小程序版本号 / 提交 / 标签 / 上传结果、待用户核对项、回退命令（未执行）。
