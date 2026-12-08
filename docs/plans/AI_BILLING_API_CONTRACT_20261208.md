# AI 收费服务接入说明（第一期：只计量）

给以后要接入收费服务的系统看。第一期只记“谁、为了什么、用哪个模型、花了多少”，**不拦截、不扣费**。
设计 `docs/plans/AI_BILLING_DESIGN_20261208.md`，计划 `docs/plans/AI_BILLING_PHASE1_PLAN_20261208.md`，部署 `docs/DEPLOYMENT.md` 第 20 章。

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

## 第二期会变的地方

- `authorize` 可能返回 `{"allowed":false,"mode":…,"reason":"NOT_ENTITLED"|"EXPIRED"|"QUOTA_EXHAUSTED"}`：
  - `NOT_ENTITLED`：这家公司 / 这个塘没开通这项功能；
  - `EXPIRED`：开通已过期；
  - `QUOTA_EXHAUSTED`：本周期额度用完。
- **调用方现在就要想好被拒时的表现**：不发模型请求，给用户一句明确的提示（按原因区分），任务记为“未开通 / 已过期 / 额度用完”一类的终态，不要当成失败去重试。
  收费服务连不上时仍然放行（fail-open 不变）。
- 会新增查额度接口 `GET /v1/tenants/{公司}/quota`，以及点数（功能表里的倍率参与计算）、会员、价格等；第一期的接口和字段保持兼容。
