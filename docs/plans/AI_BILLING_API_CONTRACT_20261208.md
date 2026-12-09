# AI 收费服务接入说明（第一期：只计量；第二期：开通与额度）

给以后要接入收费服务的系统看。第一期只记“谁、为了什么、用哪个模型、花了多少”，**不拦截、不扣费**。
设计 `docs/plans/AI_BILLING_DESIGN_20261208.md`，计划 `docs/plans/AI_BILLING_PHASE1_PLAN_20261208.md`，部署 `docs/DEPLOYMENT.md` 第 20 章。
第二期（开通与额度）见文末“第二期：开通与额度”：设计 `docs/plans/AI_BILLING_PHASE2_DESIGN_20261209.md`，计划 `docs/plans/AI_BILLING_PHASE2_PLAN_20261209.md`，部署 `docs/DEPLOYMENT.md` 第 21 章。

**铁律：收费服务出任何故障都不能影响原功能。** 连不上、超时、返回错误、配置缺失，模型调用照常进行；计量代码里的异常一律吞掉并打日志，不向业务代码抛。
没配置 `HUAI_BILLING_URL` 的进程完全不计量。

## A. 一次调用的唯一编号

`(system, feature, source_id, attempt, seq)`。`system` 第一期恒为 `IOT`。`seq` 是同一个 `billing_call` 里第几次发请求，从 1 起。
同一编号只记一行用量：重复上报（例如第一次其实成功了但回应丢了，之后又补报）返回 `recorded=false` 和同样的成本。

| 功能代码 | 名称 | 谁出钱 | source_id | attempt | 涉及的塘 |
|---|---|---|---|---|---|
| `KB_RECOGNITION` | 知识库拍照 AI 识别 | TENANT | `job_id` | 任务的 `attempt_no`（1 或 2） | 任务的 `unit_id`，可空 |
| `QUALITY_REPORT_AI` | 养殖质量报告 AI 解读 | TENANT | `job_id` | 任务的 `attempts` | 快照里的 `scope.unit_ids` |
| `KOI_DAILY_SUMMARY` | 锦鲤每日摘要 | TENANT | `<unit_id>:<日期>:<12 位随机十六进制>` | 1 | 该池 |
| `LAB_DOCUMENT` | 检测报告识别 | TENANT | 出口的 `attempt_id` | 1 | 本期不带 |
| `KOI_SCORING` | 锦鲤品相评分 | TENANT | `score_id` | 1 | 鱼当前的池，可空 |
| `AI_REPORT_INSURER` | AI 分析报告（承保基地） | PLATFORM | `job_id` | 任务的 `attempts` | 报告涉及的全部单元 |
| `POND_MAP` | 塘口地图识别 | PLATFORM | `job_id` | 任务的 `attempts` | 无 |
| `SENSOR_DOCUMENT` | 传感器说明书识别 | PLATFORM | `job_id` | 任务的 `attempts` | 无 |

锦鲤摘要没有任务编号，而且在可重跑的事务里调用，同一池同一天可能真的调多次，每次都是真花钱，所以用随机尾巴让每次调用各算一笔。
新系统要新的 `system` 代码和功能代码：功能没登记也照样记账（成本按模型算，功能出现在后台“未登记”列表里），再到后台补登记名称和谁出钱。

## B. 结果四种

| outcome | 意思 | 谁决定 |
|---|---|---|
| `SUCCEEDED` | 模型回了，结果被采用 | `billing_call` 正常结束且没调 `reject()` |
| `REJECTED` | 模型回了，结果没被采用 | 调了 `call.reject()`，或拿到回应后 `with` 块里抛了异常 |
| `FAILED` | 确定没成（鉴权失败、被限流） | transport 抛的异常带 `code` 且以 `_AUTH_FAILED` / `_RATE_LIMITED` 结尾 |
| `UNKNOWN` | 不知道成没成（超时、断线） | transport 抛的其他异常 |

`REJECTED` 的成本照记（模型已经回了，钱已经花了），和 `SUCCEEDED` 分开统计。
进程在调用途中被杀：只留下 `authorize` 那一行、没有用量行，后台按“未回报”单列。

## C. 收费服务接口

只听 `127.0.0.1:8096`，除 `/v1/health` 外都要 `Authorization: Bearer <令牌>`。

```
POST /v1/authorize
  请求 {"system","feature","source_id","attempt","seq","tenant_id"|null,"object_ids":[...],"model"}
  回应 {"allowed":true,"mode":"METER_ONLY","reason":null}

POST /v1/usage
  请求 上面全部字段 + {"outcome","input_tokens"|null,"image_tokens"|null,"output_tokens"|null,
                      "calls"|null,"images"|null,"seconds"|null,"occurred_at"|null}
  回应 {"recorded":true|false,"cost_yuan":"0.001234"|null,"priced":true|false}

GET  /v1/admin/models            → {"items":[模型…],"unregistered":[{"model_code","calls","last_seen"}]}
PUT  /v1/admin/models/{model_code}        请求 {"provider","meter_kind","display_name","tiers"?,"unit_price"?,"actor"}
GET  /v1/admin/features          → {"items":[功能…],"unregistered":[{"system","feature_code","calls","last_seen"}]}
PUT  /v1/admin/features/{system}/{feature_code}   请求 {"name","payer","multiplier","actor"}
GET  /v1/admin/usage/summary?from=YYYY-MM-DD&to=YYYY-MM-DD[&tenant_id&feature&model]
                                 → {"rows":[…],"unreported":[…],"truncated":false}
GET  /v1/admin/usage/records?from&to[&tenant_id&feature&model&limit&before]
                                 → {"items":[…],"next_before":"…"|null}
GET  /v1/health                  → {"ok":true}   （不要令牌，不碰数据库）
```

- 令牌分两种 scope：`METER`（记账用）和 `ADMIN`（管理用，只发给 8081）。`METER` 令牌调 `/v1/admin/*`、`ADMIN` 令牌调 `/v1/authorize` 或 `/v1/usage` 都返回 403 `BILLING_SCOPE_FORBIDDEN`。数据库里只存令牌的 sha256 十六进制。
- 两个管理保存接口的请求体**必须带 `actor`**（操作人编号，写进修改记录）。平台后台经 8081 转发时由 8081 填入当前后台用户的编号，浏览器不传。
- 模型项：`{"model_code","provider","meter_kind","display_name","price":{"price_id","effective_from","tiers":[{"up_to_input_tokens":32000|null,"input":"0.8","output":"2.7"}],"unit_price":"0.05"|null}|null}`。
- `meter_kind`：`TOKEN`（用 `tiers`）、`CALL` / `IMAGE` / `SECOND`（用 `unit_price`，元每次 / 每张 / 每秒）。`PUT` 不带 `tiers` 和 `unit_price` 时不动价格；
  带了就新增一条从现在起生效的价格，旧价格不改（旧用量保留当时的单价和成本）。输入 token 正好等于分档上限时落在该档内。
- 金额：数据库里用 `numeric`，单位元，成本保留 6 位小数；接口里金额以字符串传。token 单价单位是“元 / 百万 token”。没登记价格的模型照样记一行，成本为空、`priced=false`。
- summary 的行固定按“北京时间的日 × 公司 × 功能 × 模型 × 结果 × 谁出钱”汇总：
  `{"day","tenant_id","feature_code","model_code","outcome","payer","calls","input_tokens","image_tokens","output_tokens","seconds","cost_yuan","unpriced_calls"}`，
  `unpriced_calls` 是记账时模型没有任何登记价格（`price_id` 为空）的调用次数，不含导入的历史行；有价格但没有用量（如失败、结果不明）的调用成本也为空，但不算在内。
  最多 5000 行，超了 `truncated=true`。`unreported` 是 15 分钟前已放行却没有用量的调用：`{"day","tenant_id","feature_code","model_code","calls"}`。日期范围最多 92 天。
- records 每页最多 200 条，按时间倒序，`before` 是上一页最后一条的 `created_at`。
- 错误体 `{"error":{"code":"…"}}`：
  - 401 `BILLING_UNAUTHORIZED`：令牌不认识或已停用；
  - 403 `BILLING_SCOPE_FORBIDDEN`：记账令牌调管理接口、管理令牌放行或记用量，或请求里的 `system` 和令牌登记的不一致；
  - 422 `BILLING_REQUEST_INVALID`；
  - 503 `BILLING_UNAVAILABLE`：数据库不可用等，不透出内部信息。
- 字段限制：`feature`、`system` 匹配 `^[A-Z][A-Z0-9_]{1,39}$`；`model`、`source_id` 匹配 `^[A-Za-z0-9_.:-]{1,128}$`；
  `tenant_id` 和 `object_ids` 的每项匹配 `^[A-Za-z0-9_-]{1,64}$`，`object_ids` 最多 200 个；`attempt`、`seq` 是 1–999 的整数；
  token 数、次数、张数是 0–10^10 的整数或空；`seconds` 是 0–86400 的数或空。
- 收费服务只存编号（公司、塘），不存公司名、塘名；页面上的名称由各系统自己换出来。

## D. 环境变量

| 进程 | 变量 | 说明 |
|---|---|---|
| 收费服务 | `HUAI_BILLING_POSTGRES_DSN_FILE`、`HUAI_BILLING_POSTGRES_PASSWORD_FILE` | 受保护文件；DSN 里的 `user` 必须是 `huahai_billing_login`，不许带口令 |
| 调用方（农事各进程、说明书识别、检测报告出口、以后的新系统） | `HUAI_BILLING_URL` | 必须形如 `http://127.0.0.1:<端口>`；不设就不计量 |
| 同上 | `HUAI_BILLING_TOKEN_FILE` | 受保护文件（属主是进程用户本人、0600），内容是 32–256 个不含空白的字符 |
| 同上 | `HUAI_BILLING_SPOOL_DIR` | 可选；本地留存目录，必须是绝对路径且进程可写。不设时连不上收费服务的用量只打日志、会丢 |
| 8081 | `HUAI_ADMIN_BILLING_URL`、`HUAI_ADMIN_BILLING_TOKEN_FILE` | 要么都设要么都不设；不设时收费页面的接口返回 503。8081 调收费服务的超时是 10 秒 |

## 怎么接入

1. **拿令牌**：找运维按 `docs/DEPLOYMENT.md` 20.7 给你的进程生成一个 `METER` 令牌并登记（调用方名字例如 `<系统>-<进程>`，`system` 用你系统的代码）。
   令牌文件 0600、属主是你的进程用户。**令牌和它的哈希都不要贴进聊天、工单、提交。**
2. **配环境变量**：上面 D 表的三个 `HUAI_BILLING_*`。进程用户要能写留存目录（systemd 单元给一个 `StateDirectory`）。
3. **调用前 `authorize`、调用后 `usage`**，两种写法任选：
   - **Python 进程用 `huahai_billing`**（推荐，fail-open、熔断、留存补报都已做好）：
     - 进程启动时调一次 `huahai_billing.meter.configure_from_env()`（配置有误只打 ERROR、按不计量处理，不会让进程起不来）。
     - 模型走 HTTP 的：把原来的 `transport(endpoint, token, body, timeout)` 包成 `metered_transport(transport, read_usage=…)`
       （OpenAI 兼容回应用默认的 `openai_usage`；流式回应要自己解出带 `usage` 的字典）。
     - 业务代码用 `with billing_call("<功能代码>", tenant_id=…, source_id=…, attempt=…, object_ids=[…]) as call:` 包住“发请求 → 判断结果能不能用”这一段；
       结果不采用时调 `call.reject()`。在这个范围里每发一次请求自动 `authorize` 一次、结束时按 B 表报一次用量。
     - 不走 HTTP 的模型（本地子进程等）：在 `billing_call` 里自己 `call.begin(model)`、结束后 `call.finish(outcome, Usage(calls=…, seconds=…))`。
     - 只想直接用客户端：`huahai_billing.client.client_from_env()` 得到 `BillingClient`，`authorize(CallKey(...), tenant_id=…, object_ids=…, model=…)`、
       `report(CallKey(...), …, outcome=…, usage=Usage(...))`。这两个方法永远不抛异常。
   - **其他语言直接发 HTTP**：照 C 的接口，`Authorization: Bearer <令牌>`；**超时要短**（客户端用 1.5 秒），关掉代理、不跟随重定向。
4. **连不上时放行并留存补报**：`authorize` 连不上、超时、返回非 200 都当放行；`usage` 发不出去就把请求体原样写进本地留存目录（每个调用编号一个文件），
   之后连上时再按原样重发。服务端按调用编号幂等，同一笔只算一次；重发得到 422 的放到一边、不再重发（内容本身有问题）。
   连不上后熔断一段时间（客户端是一次连不上就熔断 30 秒）不再尝试，避免每次模型调用都等超时。

## 第二期：开通与额度（已实现，迁移 113–116）

第一期的接口和字段全部保持兼容；“故障即放行”不变：`authorize`、`check`、`quota` 连不上、超时、出错、回了认不出的东西，一律当作放行（`quota` 当作“不知道”）。

### 总开关三档

全局一个开关 `ENFORCEMENT_MODE`（平台后台“价格与参数”栏改，必须填原因，留记录），不按公司分：

| 档位 | `authorize` / `check` 回什么 | 额度 |
|---|---|---|
| `METER_ONLY`（上线默认） | 永远 `{"allowed":true,"mode":"METER_ONLY","reason":null,"denied_objects":[]}`，即第一期的三项加一个空的 `denied_objects` | 有有效权益的公司照扣（上线时没有权益，等于不扣） |
| `OBSERVE` | 永远放行，多一项 `"would_deny"`：如果真拦截会是什么原因，不会被拦时为 `null` | 同上 |
| `ENFORCE` | 按下面的判断：`{"allowed":false,"mode":"ENFORCE","reason":"…","denied_objects":[没过的对象…]}` 或放行 | 同上；另有“第一次用完自动送”（**只在这一档**、每家公司只送一次、只送当周） |

### 判断顺序与原因码

只有功能登记为公司出钱（`payer = TENANT`）且带了 `tenant_id` 的调用才判断；平台出钱、没登记的功能、没带公司的调用一律放行。

1. 带了 `object_ids`：每个对象此刻都要有有效权益。没过的对象列进 `denied_objects`；它们都开通过（只是到期了）→ `EXPIRED`，否则 → `NOT_ENTITLED`。
2. 没带对象：公司此刻有任一有效权益即可，否则同上按“开通过没有”分 `EXPIRED` / `NOT_ENTITLED`。
3. 本周已用 ≥ 本周总额度 → `QUOTA_EXHAUSTED`。周按北京时间周一 0 点起算。

| `reason` | 意思 | 给页面的 402 原因码 |
|---|---|---|
| `NOT_ENTITLED` | 从没开通过 | `AI_NOT_ENTITLED` |
| `EXPIRED` | 开通过，已到期 | `AI_EXPIRED` |
| `QUOTA_EXHAUSTED` | 本周额度用完，周一 0 点重置 | `AI_QUOTA_EXHAUSTED` |

调用方认不出的 `reason` 一律放行并打日志（按协议不一致处理，不把用户挡在门外）。

### 新接口

```
POST /v1/check                         （两种令牌都行；不写任何表）
  请求 {"system","feature","tenant_id"|null,"object_ids":[...]}
  回应 同 authorize（含 OBSERVE 下的 would_deny）

GET  /v1/tenants/{tenant_id}/quota     （两种令牌都行；只读）
  回应 {"mode","status","expires_at","days_left","percent","warn","resets_at",
        "entitled_object_ids":[...],"bonus_notice":true|false}
```

- `check` 的 `system` 必须和令牌登记的一致，否则 403 `BILLING_SCOPE_FORBIDDEN`；字段限制同 C。
- `status` ∈ `NONE` / `TRIAL` / `GIFT` / `ACTIVE` / `EXPIRING` / `EXPIRED`；`percent` 是本周已用百分比（0–100 的整数），公司没有有效权益时为 `null`；
  `warn` 表示已到提醒线；`resets_at` 是下周一 0 点；`entitled_object_ids` 是此刻有有效权益的对象；`bonus_notice` 表示本周送过“第一次用完自动送”。
- 管理接口（`/v1/admin/settings`、`categories`、`promotions`、`tenants`、`tenants/{t}/objects`、`quote`、`orders`、`grants`、`watchlist` 等）只认管理令牌，
  只给 8081 用；新错误码 404 `BILLING_NOT_FOUND`、409 `BILLING_CONFLICT`（版本不符、状态不允许、已有待确认订单）、409 `BILLING_NOT_VERIFIED`（所选对象没核定）。
- 建订单、记退款、赠送都带 `command_id` 做幂等：同一 `command_id` 再来一次时直接返回第一次的结果，**请求体不同也一样**（先写的为准，后来的内容被忽略，不报错）。
  要换内容就换一个新的 `command_id`。
- 加量包（`ADDON`）记退款只记钱和订单状态，**不收回本周已加的额度**（加的额度只在下单那一周有效，周一 0 点自然清掉）。平台后台记退款弹窗对加量包订单有同样提示。
- 公司 AI 会员页的加量档位在第二期**写死为 50% / 100%**（`admin-web/src/aiMembership/aiMembership.api.ts` 的 `ADDON_TIERS`）。
  只改参数 `ADDON.tiers` 不会改变公司页能选的档位，要连页面一起改。
- **页面上不出现点数、成本、“这次消耗多少”**；给公司看的只有百分比和“周一 0 点重置”。

### Python 客户端

- `BillingClient.check(*, feature, tenant_id, object_ids, timeout=None, system="IOT") -> Decision`：**带 `system`**（其他系统接入时传自己的代码）；
  `Decision` 是 `(allowed, mode, reason, reachable, denied_objects)`，拿不到答案时 `allowed=True`、`reachable=False`。永不抛错。
- `BillingClient.quota(tenant_id, *, timeout=None) -> dict | None`：上面的 `quota` 应答；连不上、出错、形状不对回 `None`。永不抛错。
- `huahai_billing.meter.check(feature, *, tenant_id, object_ids=())`：用进程配置的客户端和 `system`（`configure(..., system=…)`），没配置时放行。
- 用户点按钮的那一刻（建任务之前）用 `check` 预查，超时要短（8081 用 1.5 秒）。

### `BillingDenied`：被拒时调用方怎么做

`metered_transport` 在 `authorize` 明确回 `allowed=false` 时**不发模型请求、不报用量**，抛 `huahai_billing.meter.BillingDenied`（`.reason`、`.denied_objects`）。
它是计量代码唯一会抛给业务的异常，只在 `ENFORCE` 档出现。不走 HTTP 的模型用 `call.begin(model)` 时自己看返回的 `Decision.allowed`。调用方的要求：

- **不当成故障**：不重试、不换后备模型、不算失败次数、不报警；任务以专门的“被拒”原因结束（不是“失败”）。
- **按原因给出明确提示**：没开通 / 已到期 / 本周额度用完，分开说；能办理的人给“去开通 / 去续费 / 加量”，其他人给“请联系公司管理员”。
- 页面接口被拒回 **HTTP 402** 加上表的原因码，**不用 403**（小程序把公司接口的 403 当成授权失效）。
- 只有一个错误码字段、且有前缀约束的地方，把原因码接在前缀后面存。例：拍照识别任务的错误码只收 `KB_RECOGNITION_` 开头的，存成
  `KB_RECOGNITION_AI_NOT_ENTITLED` / `KB_RECOGNITION_AI_EXPIRED` / `KB_RECOGNITION_AI_QUOTA_EXHAUSTED`。
- 有现成降级的照用：质量报告只出程序分析、锦鲤每日摘要用规则文字。
- 带对象调用时把涉及的塘、地块都放进 `object_ids`，拦截按对象判断；不带对象只看公司。

### 公司版 AI 分析报告的查看条件（IOT 系统，迁移 116）

- 总开关为 `OBSERVE` / `ENFORCE` 时：平台手动开关关着，但报告涉及的塘和地块里至少有一个在 `quota` 的 `entitled_object_ids` 里，公司也能看这份公司版报告。
- `METER_ONLY`、收费服务没接或连不上（`quota` 回 `None`）时：不调 116 的函数，和第一期一样只看手动开关。收费服务故障不能把报告放给所有公司。
- 换到 `OBSERVE` 就会生效（不必等 `ENFORCE`），换回 `METER_ONLY` 立即恢复第一期行为。
