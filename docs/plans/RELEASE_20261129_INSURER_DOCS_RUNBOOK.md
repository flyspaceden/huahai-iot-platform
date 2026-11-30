# 2026-11-29 合并发布清单：保险公司查看授权（070–077）+ 资质与检测资料分类（062）

**状态：未发布。下面每一个改动生产的动作都要用户单独点头（见第 0 节）。**

本清单把下面几份合成一份，按本清单执行；几份来源说法不一致时，以本清单为准：

- `docs/DEPLOYMENT.md` §16（16.1–16.9，保险公司第 1–5 期）及其引用的 §10.7.4(d)；
- `docs/plans/LAB_DOCUMENT_CATEGORY_RELEASE_20261129.md`（资料分类）；
- `.superpowers/sdd/RELEASE_20261129_INSURER/` 下的 `platform-merge-report.md`、`merge-review-report.md`、`rehearsal-report.md`、`miniapp-merge-report.md`。

| 部分 | 来源 |
|---|---|
| 后端 + 迁移 + 网页 | 平台分支 `claude/release-20261129-insurer`：线上 `a667005` → `76ad89b`（并入资料分类 062）→ `8364846`（并入保险第 1–5 期 070–077）→ `1e9d748`（保险只看塘级资料），再加本清单这一次文档提交（代码与 `1e9d748` 相同） |
| 小程序 | 小程序分支 `claude/mini-release-20261129-insurer` @ `b0fba28`（含线上开发版 `98d6e39` + 保险分包 + 资料分类） |
| release 目录（建议） | `/opt/huahai-iot-releases/farm-20261129-insurer/platform`（上一版：`/opt/huahai-iot-releases/farm-20261129-screen/platform`，后端 `a667005`） |
| systemd drop-in 后缀（建议） | `-insurer-20261129.conf`（上一版 `-screen-20261129.conf`；文件名前缀要排在上一版之后，见 4.2） |

**写法约定**：

- 标【上线当天核对 #n】的是文档里查不到、不能编的东西，上线当天先查清楚、写进部署记录再往下做。第 11 节汇总了全部占位。
- 数据库命令都以 `huahai_owner` 执行（与 §16 相同），在新 release 目录里执行，好让 `sql/…` 相对路径对得上。登录服务器和以 `huahai_owner` 连库的方式【上线当天核对 #1】。
- 下文为了少打字，先在那个 shell 里定义两个函数：

```bash
cd /opt/huahai-iot-releases/farm-20261129-insurer/platform
contract() { psql -X -d huahai_iot -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"; }
up()   { PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f "sql/baseline/next/$1.sql"; }
down() { PGOPTIONS='-c lock_timeout=5s' psql -X -v ON_ERROR_STOP=1 -d huahai_iot -f "sql/baseline/next/rollback/$1_down.sql"; }
# 契约正常值：t|39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1
```

---

## 0. 需要用户逐项授权的动作

一项一问，前一项做完、核对通过后再问下一项。不能把几项合成一次授权。

| # | 动作 | 对应章节 |
|---|---|---|
| A1 | 把新代码上传到服务器 release 目录（只放文件，不启用） | 1.3 |
| A2 | 生产数据库备份 | 2 |
| A3 | 在生产执行迁移 062 → 070 → … → 077 | 3 |
| A4 | 换后端代码：API 与全部 farm worker 切到新 release 并重启 | 4 |
| A5 | nginx 放行：农事 edge + relay 两层、后台 edge + IoT 两台 | 5 |
| A6 | 网页：admin-web 增量上传，最后换 `index.html` | 6 |
| A7 | 小程序：上传开发版（版本号建议 `0.6.5-rc.20261129`，用户先确认版本号） | 7 |
| A8 | 小程序：设为体验版 | 7 |
| A9 | 小程序：提交审核 | 7 |
| A10 | 小程序：审核通过后发布 | 7 |
| A11 | 上线后走查：在生产建测试保险公司、加测试人员、授权、建大屏幕账号、让演练塘真出一次预警 | 8 |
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
  - 迁移文件 sha256 前 12 位（上线当天在服务器上复核，见 1.2 第 6 条）：
    062 `16bf9130b0ad`、070 `f9a1ff6e8078`、071 `592a8924f538`、072 `77319f59dd2c`、073 `04bb336aeaab`、074 `49da5bbb66b6`、075 `a766c01f25a3`、076 `d8532338bb33`、077 `8381eed50daf`；
    回退 062 `e436fcf2e5d3`、070 `fbdb6bc5fbec`、071 `ba909394c212`、072 `1f8fc0b19fdd`、073 `6574b3c0f259`、074 `dff5233ff3e4`、075 `a8774f01393d`、076 `08be81a6617a`、077 `9ba80a6fee73`。
  - **演练没覆盖的**：生产备份里没有保险公司数据，075 / 077 回退里“停用账号 + 行级安全自检”只在 0 行时跑过；`runtime_task_scopes('notifications')` 前后都是 0 行，检验偏弱；**养殖公司成员扫码登录仍成功没实测**（075 改了扫码三个函数，放到 8.4 上线后核对）；没验证非超级用户执行路径。
- **测试对照基线 `a667005`**（`platform-merge-report.md` 第 5 节、`miniapp-merge-report.md` 第 3 节）：
  - 后端：基线 136 条失败 → 合并后 138 条，基线的 136 条都在，多出的 2 条原因见 10.1，都不是代码问题。
  - admin-web：`npm run typecheck` 通过；`npm test` 基线和合并后都是同样 8 条失败。
  - 小程序：`npm run check` PASS；`node --test ../tests/*.test.cjs` 391 条全过；`npm test` 61 条失败与基线相同。

### 1.2 上线当天要核对的（只读，结果写进部署记录）

1. **服务器上的后端确实还是 `a667005`，此后没人发过版**：

   ```bash
   cat /opt/huahai-iot-releases/farm-20261129-screen/platform/RELEASE-SHA.txt   # 期望 a6670053510a…
   ls -lt /opt/huahai-iot-releases/ | head                                       # 最新的应是 farm-20261129-screen
   # 每个在跑的 huahai 单元都在 farm-20261129-screen 上
   for u in $(systemctl list-units 'huahai-*' --type=service --state=running --no-legend | awk '{print $1}'); do
     pid=$(systemctl show -p MainPID --value "$u"); echo "$u $pid $(readlink /proc/$pid/cwd)"; done
   # 有没有比上一版 drop-in 更新的 drop-in
   find /etc/systemd/system -name '*.conf' -newer "$(ls /etc/systemd/system/huahai-iot-admin.service.d/*-screen-20261129.conf)"
   ```

   判据：SHA 是 `a667005`；没有比 `farm-20261129-screen` 更新的 release 目录；单元都在它上面（例外照 #3 的清单记下）；`find` 没有输出。
   **不满足就停**：有人在 `a667005` 之后发过版，要先把那个提交合进本分支、重跑测试和审查，再回来。

   运行中的单元完整清单（含 `@` 实例；`huahai-farm-market-export`、`huahai-farm-water-analysis` 当前跑在哪个 release）【上线当天核对 #3】——把上面循环的输出原样存进部署记录，下文叫“单元清单”。
2. **生产库还没有本次的对象**：

   ```bash
   psql -X -d huahai_iot -Atc "SELECT to_regclass('farm.insurers'), to_regclass('iam.insurer_display_accounts'), (SELECT count(*) FROM information_schema.columns WHERE table_schema='farm' AND table_name='lab_documents' AND column_name='category')"
   # 期望 ||0（两个空、一个 0）
   contract                                                                     # 期望 t|39d7a31c…f8b1
   psql -X -d huahai_iot -Atc "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"
   # 期望 fdbf62fee8e95e2250e68515e2652b14
   ```

   不符就停，问清楚是谁执行过什么。
3. **执行者角色**（§10.7.4(d) + §16.9）：

   ```bash
   psql -X -d huahai_iot -Atc "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('huahai_owner','huahai_admin_rpc_owner','huahai_farm_runtime','huahai_admin_login') ORDER BY rolname"
   # huahai_owner 那行：rolsuper 或 rolbypassrls 至少一个是 t
   psql -X -d huahai_iot -Atc "SELECT r.rolsuper OR (pg_has_role(current_user,'huahai_admin_data_rpc_owner','MEMBER') AND pg_has_role(current_user,'huahai_admin_rpc_owner','MEMBER')) FROM pg_roles r WHERE r.rolname = current_user"
   # 必须是 t
   ```

   不是 `t`：077 会整体回滚（安全，但上线卡住）；077 回退的自检也会拒绝。先停，问用户换执行者。
4. **磁盘空间**：

   ```bash
   df -h /data /opt /var
   psql -X -d huahai_iot -Atc "SELECT pg_size_pretty(pg_database_size('huahai_iot'))"
   ```

   判据：备份所在分区剩余空间远大于库大小（`-Fc` 压缩后比库小，但至少留库大小的 2 倍余量）；`/opt` 放得下一份 release。不够就停。
5. **备份位置**：建议 `/data/backups/huahai-release-20261129-insurer/`（沿用上一次 `/data/backups/huahai-release-20261128/` 的命名）。实际放哪个分区【上线当天核对 #2】。
6. **线上小程序当前版本号**【上线当天核对 #11】：在微信公众平台“版本管理”看开发版 / 体验版 / 线上版各是哪个号，用来定 7.2 的版本号。

### 1.3 打包并上传 release 目录（授权 A1，不启用）

1. 本机：

   ```bash
   cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-release-20261129-insurer
   git status --short            # 必须为空
   git rev-parse HEAD            # 记下，下文叫 <REL_SHA>
   git archive --format=tar.gz -o /tmp/farm-20261129-insurer.tgz HEAD
   ```

2. 上传、解到 `/opt/huahai-iot-releases/farm-20261129-insurer/platform`，写 `RELEASE-SHA.txt`（内容 `<REL_SHA>`）。
   上一版目录里除代码外还有什么（venv 用的是哪份、有没有 `release-slim.tgz` 之类、属主和权限）【上线当天核对 #12】：
   `ls -la /opt/huahai-iot-releases/farm-20261129-screen/ /opt/huahai-iot-releases/farm-20261129-screen/platform`，新目录照着做成一样的结构。
3. 判据：

   ```bash
   cd /opt/huahai-iot-releases/farm-20261129-insurer/platform
   cat RELEASE-SHA.txt
   sha256sum sql/baseline/next/062*.sql sql/baseline/next/07[0-7]*.sql sql/baseline/next/rollback/062*.sql sql/baseline/next/rollback/07[0-7]*.sql | cut -c1-12
   ```

   18 个前缀与 1.1 列的完全一致。不一致就停（说明上传的不是演练过的那份）。

---

## 2. 备份（授权 A2）

```bash
B=/data/backups/huahai-release-20261129-insurer      # 以 1.2 第 5 条核对后的位置为准
mkdir -p "$B"
pg_dump -Fc -d huahai_iot -f "$B/database.dump"
sha256sum "$B/database.dump" > "$B/database.dump.sha256"
pg_restore -l "$B/database.dump" | grep -c 'TABLE DATA'          # 大于 0
pg_restore -l "$B/database.dump" | grep -E 'lab_documents|invalidate_quality_reports' | head   # 资料分类要求的对象在
```

同时存下“换之前是什么样”，回退要用：

```bash
# systemd drop-in 现状
find /etc/systemd/system -path '*huahai*' -name '*.conf' | sort > "$B/dropins-before.txt"
# 每个单元当前的 release（1.2 第 1 条的循环输出）
… > "$B/units-before.txt"
# 网页当前 index.html（路径见第 6 节）
cp <静态目录>/index.html "$B/web-index.before.html"
# 四份 nginx map（路径见第 5 节）
cp <各 map 文件> "$B/"
```

判据：`database.dump` 非空、sha256 已写、`pg_restore -l` 能列出内容；`web-index.before.html` 和 nginx map 副本都在。失败（磁盘满、权限）就停，不往下走。

---

## 3. 迁移（授权 A3）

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
psql -X -d huahai_iot -Atc "SELECT category, scope_level, count(*) FROM farm.lab_documents GROUP BY 1,2"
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
psql -X -d huahai_iot -Atc "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"
```

- 072 之后、073 之前契约短暂为 `f`，历史索引进程会因 `CONTRACT_MISMATCH` 自停，073 后恢复——所以两条连着跑。
- **073 之后立即断言**：`contract` 必须是 `t|39d7a31c6bba2000e9037ea7f9df433f3c304ebe4bb79dbb853c7a7f39bbf8b1`，指纹必须是 `8bc099a9557a88b46fb7f6e8a30b999c`。
- **不是 `t`、或 073 报错中止**（生产上 `can_read_unit` 的指纹和 073 写死的不同）：立即 `down 073_history_contract_reapprove_insurer; down 072_insurer_read_access`（073 中止时只回 072），`contract` 回到 `t`，**不要换代码**，停下报告用户（要拿新备份重算、改 073、重新演练）。
  注：§16.2 这里写的是“按 16.4 回退”，实际回退步骤在 §16.5，以本条为准。

070–073 的权限核对（§16.2）：

```bash
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_farm_runtime','farm.current_insurer()','EXECUTE'), has_function_privilege('huahai_admin_login','admin_rpc.insurer_list()','EXECUTE'), has_table_privilege('huahai_farm_runtime','farm.insurers','SELECT'), has_function_privilege('public','admin_rpc.insurer_list()','EXECUTE')"
# 期望 t|t|f|f
psql -X -d huahai_iot -Atc "SELECT count(*) FROM pg_trigger WHERE tgname='guard_insurer_membership'"   # 期望 1
```

### 3.7 074 第 2 期

```bash
up 074_insurer_phase2 && contract
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)','EXECUTE'), has_function_privilege('public','admin_rpc.insurer_member_unbind_wechat(uuid,jsonb)','EXECUTE')"
# 期望 t|f
```

### 3.8 075 第 3 期（保险大屏、扫码登录）

```bash
up 075_insurer_screen && contract
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_screen_identity(uuid)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.insurer_preview(uuid)','EXECUTE'), has_function_privilege('public','farm.insurer_preview(uuid)','EXECUTE')"
# 期望 t|t|f
```

075 改了扫码登录的三个函数；“养殖公司成员扫码登录仍成功”演练里没测，8.4 必测。

### 3.9 076 第 4 期（保险预警提醒）

```bash
up 076_insurer_alert_push && contract
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_farm_runtime','farm.insurer_alert_reserve(uuid,text,text,text)','EXECUTE'), has_function_privilege('public','farm.insurer_alert_reserve(uuid,text,text,text)','EXECUTE'), has_table_privilege('huahai_farm_runtime','farm.insurer_alert_deliveries','SELECT')"
# 期望 t|f|f
```

076 开头自己检查 074 已执行（否则报“076 被拒绝：074 尚未执行”）。

### 3.10 077 第 5 期（大屏幕账号）——先核执行者

```bash
psql -X -d huahai_iot -Atc "SELECT r.rolsuper OR (pg_has_role(current_user,'huahai_admin_data_rpc_owner','MEMBER') AND pg_has_role(current_user,'huahai_admin_rpc_owner','MEMBER')) FROM pg_roles r WHERE r.rolname = current_user"
# 必须是 t；不是 t 就停，不执行 077
up 077_insurer_display_accounts && contract
psql -X -d huahai_iot -Atc "SELECT has_function_privilege('huahai_admin_login','admin_rpc.insurer_display_create(uuid,text,text,text,jsonb)','EXECUTE'), has_function_privilege('huahai_farm_runtime','farm.insurer_display_view()','EXECUTE'), has_function_privilege('public','farm.insurer_display_view()','EXECUTE'), has_table_privilege('huahai_farm_runtime','iam.insurer_display_accounts','SELECT')"
# 期望 t|t|f|f
psql -X -d huahai_iot -Atc "SELECT count(*) FROM pg_proc WHERE proname LIKE '%\_before\_077'"   # 期望 5
```

077 开头自己检查 075、076 已执行。

### 3.11 077 之后的禁令

- **077 之后不要单独重跑 070、072、074 的正向脚本**：它们没有守卫，会把 077 改写过的函数写回旧版（停用保险公司不再踢人、不再停用大屏幕账号；`insurer_can_read_unit` 不认大屏幕账号和平台预览）。失败方向是“看不到”，不会多看。真要重跑，从 070 一直按顺序重跑到 077。075、076 已有守卫，077 之后会直接拒绝。

### 3.12 迁移全部完成后的总核对

```bash
contract   # t|39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT to_regclass('farm.insurers'), to_regclass('iam.insurer_screen_accounts'), to_regclass('farm.insurer_alert_deliveries'), to_regclass('iam.insurer_display_accounts')"
# 四个都不为空
```

**新后端的启动检查只认 062 和 075**：farm 侧 `runtime.py` 检查 062 的四列和 `lab_document_scope_shape` 约束（缺了 `FARM_LAB_DOCUMENT_CATEGORY_CONTRACT_REQUIRED`，API 和所有 farm worker 都起不来）；后台侧 `production.py` 检查 `admin_rpc.insurer_screen_identity`（缺了 `INSURER_SCREEN_MIGRATION_REQUIRED`）。**070–074、076、077 启动时不检查**——076 没执行时保险提醒全部丢掉、事后不补；077 没执行时“大屏幕账号”页报错。所以这一步的四个 `to_regclass` 不为空是换代码的前提，靠本清单保证。

---

## 4. 换代码：API + 全部 farm worker（授权 A4）

### 4.1 要切的单元

以 1.2 第 1 条的“单元清单”为准，凡是现在跑在 `farm-20261129-screen` 上的都切到 `farm-20261129-insurer`。至少包括（名字来自 §10.4、§15.2、本次各期文档）：

| 单元 | 为什么要切 |
|---|---|
| `huahai-iot-admin.service` | 后台 API，内嵌农事接口和小程序接口；保险全部接口、资料分类接口 |
| `huahai-farm-notifications.service` | **保险预警提醒由它发**；只重启 API 不会发任何保险提醒 |
| `huahai-farm-evaluate.service` | 与 notifications 同一 release（§16.8 要求至少 evaluate、notifications 一起切） |
| `huahai-farm-lab-documents.service` 及每个 `huahai-farm-lab-documents@<实例>` | 资料分类：识别 worker 不切，新识别结果仍写旧的扫描件提示 |
| `huahai-farm-quality-reports.service` 及每个 `huahai-farm-quality-reports@<实例>` | 资料分类：资质 / 其他资料不进“机构检测原件引用”、不触发重算 |
| `huahai-farm-weather` / `huahai-farm-weather@*`、`huahai-farm-pond-map`、`huahai-farm-koi-routine` | 同一份代码，保持全部单元同一 release |
| `huahai-farm-water-analysis.service` | `a667005` 带的 AI 水质分析 worker，同上 |
| `huahai-farm-market-export.service` | 农贸市场导出；它上次单独跑在 `farm-20261128-market`。是否已在 `farm-20261129-screen` 上【上线当天核对 #3】：在就一起切；不在就保持原样，**不要删 `farm-20261128-market` 目录** |

原来没在跑的单元只加 drop-in，不启动。

### 4.2 写 drop-in

照上一版的 `-screen-20261129.conf` 复制一份，只把 release 目录名换掉：

```bash
OLD=farm-20261129-screen; NEW=farm-20261129-insurer
# <新前缀>：比上一版 drop-in 文件名多一个 z，保证排序在它之后（上一版比再上一版多一个 z）【上线当天核对 #4】
for d in /etc/systemd/system/huahai-*.service.d; do
  src=$(ls "$d"/*-screen-20261129.conf 2>/dev/null) || continue
  dst="$d/<新前缀>-insurer-20261129.conf"
  sed "s#/$OLD/#/$NEW/#g" "$src" > "$dst"
  diff "$src" "$dst"            # 只应有 release 目录名不同
done
find /etc/systemd/system -name '*-insurer-20261129.conf' | sort | tee "$B/dropins-insurer.txt"
```

- 上一版 drop-in 的确切文件名、前缀和内容（是否只有 `WorkingDirectory=` / 清空后重设的 `ExecStart=` / `PYTHONPATH`）【上线当天核对 #4】：`systemctl cat huahai-iot-admin` 看清楚再跑上面的循环。
- 模板服务的 drop-in 在 `<名字>@.service.d/`，对所有实例生效。
- 旧的 `-screen-20261129.conf` 保留不删（回退就是删掉新的这一份）。

### 4.3 重启并核对

```bash
systemctl daemon-reload
systemctl restart huahai-iot-admin
# 然后按单元清单逐个重启（模板服务按实例名）
systemctl restart huahai-farm-evaluate huahai-farm-notifications huahai-farm-lab-documents huahai-farm-quality-reports …
for u in <单元清单里的每个单元/实例>; do
  pid=$(systemctl show -p MainPID --value "$u")
  echo "$u $(systemctl is-active $u) restarts=$(systemctl show -p NRestarts --value $u) $(readlink /proc/$pid/cwd)"
done
journalctl -u huahai-iot-admin -u 'huahai-farm-*' --since '-10 min' | grep -E 'CONTRACT_REQUIRED|MIGRATION_REQUIRED|Traceback' | head
```

判据：

- 每个单元 `active`、`NRestarts` 不涨、cwd 在 `farm-20261129-insurer`；
- `journalctl` 没有 `FARM_LAB_DOCUMENT_CATEGORY_CONTRACT_REQUIRED`、`INSURER_SCREEN_MIGRATION_REQUIRED`、`FARM_IOT_READ_CONTRACT_REQUIRED`、`Traceback`；
- 新旧评价器不能同时跑（evaluate 只有一个进程，在新 release）。

失败：单元起不来或反复重启（都是 `Restart=on-failure`，会 5 秒一次崩溃循环；evaluate / notifications 停摆意味着塘口预警不产生、不发出）→ 立刻按 9.3 删新 drop-in、回旧 release，再查原因。

---

## 5. nginx 两层放行（授权 A5）

062 不改 nginx。本次只有保险公司的路由。**两层都要加，少一层就是 404。** 现网 map 文件路径：

- 后台 map（`$huahai_admin_route_allowed`），边缘机和 IoT 机各一份【上线当天核对 #6】；
- 农事 map（第一个 map `$huahai_farm_route_allowed`，**不要**放进 `$huahai_farm_admin_route_allowed`），edge 和 relay 各一份【上线当天核对 #5】。

> 上一版的 `-screen-20261129.conf` 后缀是 systemd 单元的 drop-in；nginx 这边是改两层的 map。现网 map 是一份大文件还是按功能拆成的 include 文件，上线当天看清楚再决定是“粘进原文件”还是“新建一个带 `-insurer-20261129` 后缀的 include”（同属 #5 / #6）。

### 5.1 要加的行（来源都在仓库里；`deploy/nginx/` 下的两份是 `.conf`，不是 `.example`）

| 层 | 来源文件 | 行 | 条数 | 内容 |
|---|---|---|---|---|
| 后台 edge + IoT | `deploy/nginx-admin-route-map.conf.example` | 144–161 | 18 | 第 1 期 13 条（catalog、grant-options、列表 / 新建 / 修改、人员三条、授权四条、unit-matrix）+ 第 2 期 `…/members/{id}/unbind-wechat` 1 条（第 152 行）+ 第 5 期 `display-accounts` 4 条（第 158–161 行） |
| 农事 edge + relay | `deploy/farm/nginx-farm-route-map.conf.example` | 15–17、19–33、35 | 19 | 第 1 期 `/insurer/me`、`/insurer/units`、`/insurer/units/{uuid}`；第 2 期 14 条（home、读数 / 曲线 / 设备、预警三条、AI、养殖记录、照片、资料、天气、`POST …/media/{uuid}/access`、`GET /insurer/media/{uuid}/download`）；第 3 期 `…/stations/{uuid}/geometries`；第 4 期 `PATCH /insurer/me`（第 34 行是注释） |
| 农事 edge + relay | `deploy/nginx/farm-alerts-v2-routes.conf` | 17–18 | 2 | `GET /insurer/me/alert-channels`、`POST /insurer/me/alert-subscriptions` |
| 农事 edge + relay | `deploy/nginx/farm-oa-binding-routes.conf` | 10–11 | 2 | `POST …/wechat-oa/bind-token`、`DELETE …/alert-channels/wechat-oa` |

合计：后台每层 18 条，农事每层 23 条。

不用新加的：扫码登录、`POST /api/iot/admin/v1/auth/login`、`/oa/bind`、`/oa/callback` 沿用已有放行；`as_insurer` 是查询参数，map 按 `$uri` 判断；`/screens/insurer` 是前端路径。

### 5.2 另外两件要看的

- **DELETE 方法**：示例 `deploy/farm/nginx-farm-edge.locations.conf.example` 第 82 行、`nginx-farm-relay.locations.conf.example` 第 88 行的 `limit_except GET POST PUT PATCH` 不含 DELETE（原有问题）。核对现网这两处是否放行 DELETE，否则保险人员解绑服务号会 405 / 403。现网改不改由用户定。
- **文件下载**：relay / edge 不要剥掉请求头 `X-Farm-Media-Grant`，不要缓存 `/insurer/media/…/download` 的响应。

### 5.3 每一层的做法与判据

```bash
cp <map 文件> "$B/"                  # 第 2 节已做就跳过
# 粘入上表对应行
nginx -t && nginx -s reload
```

两层都改完后，未登录探测（不带 Cookie）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://<后台域名>/api/iot/admin/v1/insurers
curl -s -o /dev/null -w '%{http_code}\n' https://<农事域名>/api/iot/farm/v1/insurer/home
curl -s -o /dev/null -w '%{http_code}\n' -X PATCH https://<农事域名>/api/iot/farm/v1/insurer/me
```

判据：401 / 403，**不能是 404**（404 = 某一层没加或放错 map）。`nginx -t` 失败就不 reload，把副本拷回去。域名用现网已有的那两个，不新增。

---

## 6. 网页（授权 A6）

admin-web 静态目录（在哪台机器、哪个路径）【上线当天核对 #7】，下文写作 `<静态目录>`。

1. 本机构建：

   ```bash
   cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-platform-release-20261129-insurer/admin-web
   npm ci
   npm run typecheck
   VITE_ADMIN_MODE=api npm run build          # 不设 VITE_ADMIN_MODE 会直接退出；不要用 demo
   grep -o 'assets/index-[^"]*\.js' dist/index.html   # 记下新入口 js 名
   ```

   判据：build 成功（包括它自带的 `verify-css-order` 检查）。
2. **增量上传，不覆盖、不删旧的带 hash 文件，先不传 `index.html`**：

   ```bash
   rsync -av --ignore-existing --exclude index.html dist/ <服务器>:<静态目录>/
   ```

3. 第 2 节已存 `web-index.before.html`；确认存在后，**最后一步**换 `index.html`：

   ```bash
   rsync -av dist/index.html <服务器>:<静态目录>/index.html
   ```

4. 判据：`curl -s https://<后台域名>/ | grep -o 'assets/index-[^"]*\.js'` 是新入口名；浏览器强制刷新后，平台超管侧栏出现“保险公司”。
5. 必须在第 4 节之后：新网页靠新后端的 `station_options` 决定能不能选“基地”归属，旧后端上不报错但功能不全。

---

## 7. 小程序（A7 上传、A8 体验版、A9 提审、A10 发布，各自单独授权）

**在后端、nginx、网页都上线并核对通过之后再上传。**旧版小程序遇到保险人员会停在“我的公司”页，不报错；旧版不带 `category` 保存时后端按检测报告处理，所以后端先上没问题。

### 7.1 上传前

```bash
cd /Users/jamesheden/Desktop/华海农业物联网/huahai-iot-miniapp-release-20261129-insurer
git status --short && git rev-parse --short HEAD      # 期望干净、b0fba28
```

- `miniprogram/config.js` 是 gitignore 的，这个 worktree 里没有。生产用的那份从哪里拷（上一次上传用的 worktree）【上线当天核对 #8】；拷进来后确认它指向生产接口，不是本机预览地址（127.0.0.1）。
- 检查：

  ```bash
  cd miniprogram && npm run check                  # 期望 PASS: 161 JavaScript syntax, 98 JSON, 51 routes, …
  node --test ../tests/*.test.cjs                  # 期望 391 全过
  ```

  `npm test` 的 61 条失败是基线已有（10.3），不阻塞。
- 在微信开发者工具或真机上走一遍：养殖公司账号进“我的公司”、塘口“检测资料”；保险测试账号进保险首页（第 8 节建好测试账号后再走保险这一半）。

### 7.2 版本号（先问用户）

建议 **`0.6.5-rc.20261129`**：仓库已有 `v0.6.3-rc.20261129`、`v0.6.4-rc.20261129` 两个标签（都已包含在本分支里）。如果 1.2 第 6 条查到 0.6.3 / 0.6.4 从没上传过，也可以用 0.6.3——由用户定。
定了以后在 `b0fba28` 打标签 `v<版本号>`（§16.6 要求上传前提交并打标签）。

### 7.3 上传 → 体验版 → 提审 → 发布

上传方式（微信开发者工具 / 命令行上传、用哪个账号）【上线当天核对 #9】。

| 步骤 | 判据 | 失败 / 回退 |
|---|---|---|
| A7 上传开发版，版本号同 7.2，备注写“保险公司查看授权 + 资质与检测资料分类” | 公众平台版本管理里出现这个开发版 | 重新上传即可 |
| A8 设为体验版 | 体验者扫码打开是新版：养殖账号塘口“检测资料”带“公司 / 基地 / 本塘”标签；保险测试账号冷启动直接进保险首页，“我的”页有扫码登录大屏、预警提醒设置 | 体验版切回上一开发版 |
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
psql -X -d huahai_iot -Atc "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"   # 8bc099a9…
```

4.3 的单元循环再跑一次，全部 `active`、cwd 在新 release、`NRestarts` 没涨。

### 8.2 保险后台页能打开

- 平台超管：侧栏有“保险公司”，列表能打开；有到期的显示“还剩 N 天”（30 天内警示色）。
- 公司管理员：侧栏没有“保险公司”；直接调 `GET /api/iot/admin/v1/insurers` 403 `ROLE_FORBIDDEN`。
- 普通养殖账号 `GET /api/iot/farm/v1/me` 照常 200、`insurer` 为 `null`。

### 8.3 建一家测试保险公司走查

测试用的手机号、测试塘（演练塘）用哪个【上线当天核对 #10】（§16.8 要求用平台自己的测试手机号、演练塘）。

1. 建测试保险公司 → 加测试人员 → 给一个有多口塘的基地开**整基地授权**，勾“报告和检测资料”和“预警”。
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
- **“一直登录”**：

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
4. 保险人员在“我的”页解除服务号绑定成功（DELETE 两层都要通，见 5.2）。
5. 平台对他“解除微信绑定” → 他扫码登录的保险大屏退回登录页。

**8.6 全部通过后才给真实保险公司开。**

### 8.7 `a667005` 的大屏改动仍正常

`a667005` 的大屏改动（指挥大屏面板、增氧建议、AI 水质分析）在本次代码里与 `a667005` 逐字相同（合并审查已核）。上线后打开指挥大屏和单塘大屏，页面布局、增氧建议、“AI 分析”显示与换代码前一致；`huahai-farm-water-analysis` 在新 release 上 `active`。
资料分类在大屏：某口塘“品质与安全检测”按资质证照 / 检测报告 / 其他资料三段显示，预览、下载正常。发布瞬间正开着“更多资料”的大屏翻页会 409（游标已变化），刷新即可。

### 8.8 测试数据收尾

走查建的测试保险公司、人员、授权、大屏幕账号：停用保留，还是删除，问用户。

---

## 9. 回退

**顺序：先回小程序 → 网页 → 代码 → nginx，再回库 077 → 076 → 075 → 074 → 073 → 072 → 071 → 070，062 最后回或不回。**
新代码还在跑时回 075 / 077 / 062 会出错（每个后台请求都调保险身份函数；启动检查要 062 的列），所以库一定在代码之后回。

### 9.1 小程序

体验版切回上一开发版；已提审的撤回审核；已发布的在公众平台回退到上一线上版本。无数据影响。

### 9.2 网页

```bash
cp "$B/web-index.before.html" <静态目录>/index.html      # 旧 hash 资源没删，直接生效
```

### 9.3 代码

```bash
xargs rm -v < "$B/dropins-insurer.txt"
systemctl daemon-reload
systemctl restart huahai-iot-admin  # 然后按单元清单逐个重启（含 @ 实例）
```

判据：每个单元 cwd 回到 `farm-20261129-screen`（与 `$B/units-before.txt` 一致）、`active`。
代码回退点：全部回退 → `a667005`（上一版目录现成）；“只回保险、保留 062” → `76ad89b`，**没有现成的 release 目录**，要另外打包；“只回 062、保留 070–077” 没有可用的代码版本（`9de9125` 不含 `a667005` 的大屏改动，不能用）。合并后的代码同时依赖两组迁移，**不能只回一组库而保留合并后的代码**。

### 9.4 nginx

两层分别把第 2 节存的 map 副本拷回去（或删掉第 5 节加的行），`nginx -t && nginx -s reload`。只回代码时这些行留着也无害（旧 API 返回 404）。

### 9.5 库：077 → 070

**先导出名单（回退前，表一删就没了）**：

```bash
psql -X -d huahai_iot -Atc "COPY (SELECT display_account_id, insurer_id, admin_user_id, name, status, created_by, created_at FROM iam.insurer_display_accounts) TO STDOUT WITH CSV" \
  > /root/insurer_display_accounts_$(date +%Y%m%d%H%M).csv      # 大屏幕账号名单（不含密码、手机号）
psql -X -d huahai_iot -Atc "COPY (SELECT admin_user_id, user_id FROM iam.insurer_screen_accounts) TO STDOUT WITH CSV" \
  > /root/insurer_screen_accounts_$(date +%Y%m%d%H%M).csv        # 075 保险扫码电脑账号名单
```

然后（再核一次执行者角色，同 3.10，必须 `t`）：

```bash
down 077_insurer_display_accounts && contract     # t
down 076_insurer_alert_push && contract            # t
down 075_insurer_screen && contract                # t
down 074_insurer_phase2 && contract                # t
down 073_history_contract_reapprove_insurer && contract   # 此时短暂 f，属预期，紧接着执行 072 回退
down 072_insurer_read_access && contract           # t|39d7a31c…f8b1
psql -X -d huahai_iot -Atc "SELECT expected_fingerprint FROM farm.history_projection_contract WHERE signature='farm.can_read_unit(uuid)'"   # fdbf62fee8e95e2250e68515e2652b14
down 071_insurer_phone_exclusive && contract       # t
down 070_insurers && contract                      # t（070 回退前再问一次用户）
```

- 每个回退文件都有顺序守卫，上层还在时拒绝；报“被拒绝”就按顺序先回上层。
- **077 回退停用全部保险大屏幕账号**（自检：有账号没能停用就报“077 回退被拒绝：有大屏幕账号没能停用”并整体回滚）；**075 回退停用全部保险扫码电脑账号**；076 回退丢掉服务号绑定、订阅额度、保险发送记录；074 回退不恢复已作废的会话；**070 回退删掉全部保险公司、人员和授权**（审计日志保留）。
- 只想下线功能、保留数据：回代码 + 回 077 → 072 即可，070、071 留着。
- 回退后再上线时恢复账号：按 §16.7“回退 075 后再执行 075”和 §16.9“回退 077 后再执行 077”的恢复 SQL，用上面导出的两份 CSV。

### 9.6 迁移中途失败（代码还没换）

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

`CommandScreen.aeration.test.tsx` 3 条、`ScreenDisabledEntries.test.tsx` 5 条，基线 `a667005` 与合并后完全相同。

### 10.3 小程序 61 条基线失败

`npm test`（`../tests/*.test.js`）361 条中 61 条失败，分布在 11 个文件（account-pages、api-network、core、daily-race、media-pages、navigation、offline-feed、photos、production-time、record-time、tasks），在 `98d6e39`、`29fa639`、`4cd4a6d` 上完全一样。

### 10.4 合并审查的 Minor

- M-1：启动检查只认 062 和 075，076 / 077 不检查（本清单 3.12 已按此写）。
- M-2：见 10.1 第 1 条。
- M-3：新用例“直接下载 404”没带凭据头，没测到“下载时重新判一次”；可补“拿凭据后把资料改成基地级再下载应 404”。
- M-4：小程序 `verify.js` 放宽后，任何被引用模块里出现 `name(` 都算通过，漏报面略大。
- M-5：`verify.js` 只查 `app.pages`，分包（insurer、koi、platform、people 共 24 页）的处理函数和文件齐全不查（这次人工核过是齐的）。
- M-6：“只回 062、保留 070–077”没有现成代码版本；见 10.1 第 2 条。

### 10.5 待用户定（不阻塞）

- 保险大屏 / 小程序要不要显示分类名（资质证照 / 检测报告 / 其他资料）：后端已返回 `category`，网页 `InsurerPondPanel.tsx` 仍统一写“检测资料”，小程序没改；要显示的话网页、小程序各改一行，下一版再发。
- 现网 `limit_except` 是否补 DELETE（5.2）。

### 10.6 范围外记录

（来源 `docs/plans/INSURER_ACCESS_PHASE2_4_RULINGS_20261129.md` 第 5 期“范围外记录”，本次未改）

- 第 3 期遗留：通过“复用影子账号”或 019 的手机邀请单，理论上能指向 075 的保险扫码电脑账号（大屏幕账号没有手机号，不受影响）。
- 077 之后单独重跑 009 / 027 / 029 / 030 / 001 / 128 / 129 会覆盖 077 给通用账号管理函数加的包装层——和 3.11 一样，正式环境不要单独重跑旧迁移。
- 另：为保险人员建的 `farm.business_users` 行回退时不删（§16.5）。

---

## 11. 上线当天核对的占位汇总

| # | 内容 | 出现位置 |
|---|---|---|
| 1 | 生产服务器登录方式、以 `huahai_owner` 连库的方式 | 写法约定 |
| 2 | 备份实际放在哪个分区 / 目录（建议 `/data/backups/huahai-release-20261129-insurer/`） | 1.2 第 5 条、第 2 节 |
| 3 | 当前运行单元的完整清单（含 `@` 实例；`market-export`、`water-analysis` 跑在哪个 release） | 1.2 第 1 条、4.1 |
| 4 | 上一版 systemd drop-in 的确切文件名（z 前缀个数）与内容，新文件名前缀 | 4.2 |
| 5 | 农事 nginx map 在 edge、relay 两层的现网文件路径（及是否拆成 include） | 第 5 节 |
| 6 | 后台 nginx map 在边缘机、IoT 机的现网文件路径（及是否拆成 include） | 第 5 节 |
| 7 | admin-web 静态目录（哪台机器、哪个路径） | 第 6 节 |
| 8 | 小程序生产 `config.js` 从哪里拷 | 7.1 |
| 9 | 小程序上传方式与账号 | 7.3 |
| 10 | 上线后走查用的测试手机号、测试塘 | 8.3 |
| 11 | 线上小程序当前开发版 / 体验版 / 线上版版本号 | 1.2 第 6 条、7.2 |
| 12 | 上一版 release 目录除代码外的结构（venv、属主权限、附带文件） | 1.3 |
