# AI 拍照识别：三端共用接口约定（2026-12-05）

设计稿：`docs/plans/KB_AI_RECOGNITION_DESIGN_20261205.md`。本文件是后端、小程序、电脑后台三份实施计划共同遵守的接口约定；三端任何一方要改这里的字段，必须先改本文件。

所有路径都在农事 API 的公司前缀下：`/api/iot/farm/v1/organizations/{org}` + 下列路径。响应统一包在现有的 `{"data": …}` 里，错误沿用现有形状：HTTP 状态码表示错误类别，响应体为 `{"error": {"reason_code": …, "message": …}, "trace_id": …}`；只有可稍后重试的错误（如 AI 识别未开放）在 `error` 里多带 `"retryable": true`，其余错误不带这个键。

## 1 权限码

| 权限项（职责设置里显示的名字） | 功能码 | 默认给谁 |
|---|---|---|
| AI 识别病虫害 | `kb_recognition.create` | 公司超级管理员、场长、技术员、养殖员、仓管员、设备员 |
| 判断识别结果 | `kb_recognition.review` | 公司超级管理员、场长、技术员 |

- 两个码都没有的人：下面所有接口 403，照片也读不到。
- 只有 `create`：能发起；能看自己发起的记录 + 关联到自己能看的塘的记录。
- 有 `review`：能看本公司全部记录、判对错。
- 平台超级管理员（电脑后台“进入公司”）：能看全部、能判；**不能发起、不能重新识别**（接口 403，`reason_code=KB_RECOGNITION_PLATFORM_READONLY`）。

## 2 上传照片

沿用现有三步：`POST /media/upload-tickets`（`purpose: "KB_RECOGNITION"`，`content_type` 只收 `image/jpeg`、`image/png`，`byte_size` ≤ 20,000,000，`sha256` 必填）→ PUT → `POST /media/{asset_id}/complete`。得到已校验的 `asset_id`。发起上传需要 `kb_recognition.create`。

看照片沿用现有 `POST /media/{asset_id}/access-url`（或小程序现有的下载方式）；能看对应识别记录的人就能看照片。

## 3 接口

### 3.1 `GET /kb-recognition/config`
需要 `create` 或 `review`（或平台超管）。
```json
{ "enabled": true,
  "max_images": 3,
  "species": [ {"key": "fish", "name": "鱼类"}, {"key": "tilapia", "name": "罗非鱼"},
               {"key": "lychee", "name": "荔枝"}, {"key": "longan", "name": "龙眼"},
               {"key": "cherry_tomato", "name": "圣女果"}, {"key": "agarwood", "name": "沉香"} ],
  "disclaimer": "AI 识别结果仅供参考，请结合现场检查确认",
  "caps": { "create": true, "review": false } }
```
`caps.create`：当前这个人能不能发起 / 重新识别（有 `kb_recognition.create`；平台超管恒为 false）。`caps.review`：能不能看全公司记录并判对错（有 `kb_recognition.review`，或平台超管）。两端显示入口和按钮**以 `caps` 为准**，不自己从权限码推断。
`enabled=false` 时两端入口显示“暂未开放”，不让发起；记录仍可看。`species[].name` 以后端现有品种清单的名字为准。
`species` 按公司类型给（2026-12-06 加锦鲤，**2026-12-07 改为锦鲤公司只保留锦鲤**）：锦鲤公司（`farm.company_business_type() = 'KOI'`）只有一项 `[{"key": "koi", "name": "锦鲤"}]`；锦鲤病害资料读不到时锦鲤公司为空列表 `[]`（不回退到其他品种，两端显示暂不可用、不让发起）。其他公司没有锦鲤，与上面逐字相同（原 6 个品种）。
两端按清单长度决定界面：清单只有一项时不显示品种选择（发起区和判对错“说错了”选条目都是），直接用那一项的 `key`；不按公司类型写死。识别记录的品种筛选跟这个清单走，保留“全部”。

### 3.2 `POST /kb-recognition-jobs`（需要 `create`）
```json
{ "client_job_id": "<uuid，幂等键>",
  "species_key": "fish",
  "asset_ids": ["<uuid>", "…最多 3 个，顺序即照片顺序"],
  "unit_id": "<uuid，可不传>",
  "note": "可不传，≤200 字" }
```
返回 201 + Job（§4）。同一 `client_job_id` 重发返回同一条记录（200）。
错误：503 `KB_RECOGNITION_DISABLED`；422 `KB_RECOGNITION_SPECIES_INVALID` / `KB_RECOGNITION_ASSET_INVALID`（不是本人上传的、不是 `KB_RECOGNITION`、未校验、重复、数量不对）/ `KB_RECOGNITION_NOTE_TOO_LONG`；塘不存在或看不到一律 **404** `KB_RECOGNITION_UNIT_NOT_FOUND`（不能用 403：小程序 `services/api.js:21` 会把公司接口的 403 当成“整个公司授权失效”锁住会话）。本约定里 403 只用于“这个人没有对应权限码”和平台只读。
按公司类型拦截（绕过界面硬发）→ 422 `KB_RECOGNITION_SPECIES_INVALID`，不建记录：非锦鲤公司发 `koi`；锦鲤公司发 `koi` 以外的品种（2026-12-07 起）。与未知品种同一错误码。只看公司类型：锦鲤资料暂时读不到（config 给空清单）时后端不额外拦，锦鲤公司发 `koi` 照样建记录，由识别时报资料不可用。
这个拦截在调库之前，先于同号重放：公司类型变了之后，用同一 `client_job_id` 重发以前已成功的请求，会收到 422 而不是 200 重放（记录其实已建好）；同号内容不同时也先回 422 而不是 409。

### 3.3 `GET /kb-recognition-jobs`
查询参数：`scope=mine|all`（默认 `mine`；`all` 需要 `review` 或平台超管，否则 403）、`species_key`、`state`、`reviewed=yes|no`、`unit_id`、`from`、`to`（日期，按创建时间）、`cursor`、`limit`（默认 20，最大 50）。
返回 `{ "items": [Job…], "next_cursor": "…或 null" }`，按创建时间倒序。列表里的 Job 不带 `result.candidates[].reason`（省流量），其余同详情。
`scope=mine` = 自己发起的 + 关联到自己能看的塘的。

### 3.4 `GET /kb-recognition-jobs/{job_id}`
返回 Job。看不到的记录一律 404。

### 3.5 `POST /kb-recognition-jobs/{job_id}/retry`（需要 `create`，且能看到这条记录）
请求 `{ "client_job_id": "<uuid>" }`。用同一组照片、同品种、同塘、同备注新建一条，`retry_of` 指向原记录。返回 201 + 新 Job。任何状态的记录都可以重新识别，包括结果未知。503 同 3.2。
按公司类型判原记录的品种不能重新识别 → 422 `KB_RECOGNITION_SPECIES_INVALID`，不建记录；这种记录的 `caps.retry` 为 false。包括：`koi` 记录而当前公司不是锦鲤公司（如公司由锦鲤改成水产后留下的旧记录）；锦鲤公司以前用其他品种（如 `fish`）发的旧记录（2026-12-07 起，照样能看、能判对错）。锦鲤资料暂时读不到时不额外拦（同 3.2）。
**顺序与影响**：后端在调库函数之前先读原记录、按公司类型拦截，所以这个 422 **先于库函数的同号重放**（与 093 库函数里“放在同号重放之后”的顺序不同，以本条为准）。影响：公司类型变化后（含 12-07 上线前后，锦鲤公司对旧鱼类记录点过“重新识别”、回包丢了），用同一 `client_job_id` 再发一次已成功的重试，会从 200 重放变成 422，新记录其实已建好、不会多建；同号内容不同时也先回 422 而不是 409。看不到的记录不在后端拦，照旧由库函数报 404。

### 3.6 `POST /kb-recognition-jobs/{job_id}/reviews`（需要 `review`，或平台超管）
```json
{ "client_command_id": "<uuid，幂等键>",
  "verdict": "CORRECT",
  "answer": { "type": "ENTRY", "species_key": "fish", "entry_id": "ich" } }
```
- `verdict=CORRECT`：`answer` 可不传（默认取 AI 排第一的候选）；传了必须是候选之一。AI 结果是 `NO_MATCH` 或 `UNCLEAR` 时判 `CORRECT` 不带 `answer`（表示“确实库里没有 / 确实看不清”）。
- `verdict=WRONG`：`answer` 必填，三选一：
  - `{"type":"ENTRY","species_key":"…","entry_id":"…"}`（按公司类型限定品种，不限于发起时选的品种：非锦鲤公司不能选 `koi` 条目；锦鲤公司只能选 `koi` 条目（2026-12-07 起，旧鱼类记录也一样，库里没有就填“库里没有：××”）；否则 422 `KB_RECOGNITION_ANSWER_INVALID`）。`verdict=CORRECT` 确认的是记录自己的候选，不受这条限制（锦鲤公司旧记录的鱼类通用候选照样能判“说对了”）；
  - `{"type":"NOT_IN_LIBRARY","name":"自己填的名称，1～60 字"}`；
  - `{"type":"UNCLEAR"}`（照片看不清、判不了）。
- 可以重复判断，最新一条为准。返回更新后的 Job。
- 判 `CORRECT` 且没带 `answer` 时，Job 里 `review.answer` 的形状：AI 结果是 `CANDIDATES` → 排第一的候选（`{"type":"ENTRY",…,"name":"…"}`）；`NO_MATCH` → `{"type":"NOT_IN_LIBRARY","name":null}`（两端显示“库里没有”）；`UNCLEAR` → `{"type":"UNCLEAR"}`（两端显示“照片看不清”）。
- 幂等：同一 `client_command_id`（3.2、3.5 的 `client_job_id` 同理）内容相同返回同一结果；内容不同返回 409 `COMMAND_PAYLOAD_CONFLICT`。
错误：409 `KB_RECOGNITION_NOT_REVIEWABLE`（记录不是 `SUCCEEDED`）；422 `KB_RECOGNITION_ANSWER_INVALID`。

## 4 Job 对象

```json
{ "job_id": "<uuid>",
  "species_key": "fish", "species_name": "鱼类",
  "unit_id": null, "unit_name": null,
  "note": "",
  "origin": "MINIAPP",
  "state": "SUCCEEDED",
  "state_label": "已完成",
  "message": "",
  "error_code": null,
  "created_at": "2026-12-05T08:00:00Z", "finished_at": "2026-12-05T08:00:07Z",
  "created_by": { "name": "张三", "is_me": true },
  "retry_of": null,
  "images": [ { "index": 1, "asset_id": "<uuid>", "width": 3000, "height": 4000 } ],
  "result": {
    "outcome": "CANDIDATES",
    "image_kind": "MICROSCOPE",
    "candidates": [
      { "species_key": "fish", "entry_id": "ich", "name": "小瓜虫", "latin": "Ichthyophthirius multifiliis",
        "likelihood": "HIGH", "likelihood_label": "可能性较高",
        "reason": "圆形虫体，可见马蹄形大核",
        "thumb": "ich-1-thumb.webp",
        "detail_available": true } ],
    "no_match_reason": null,
    "report_notice": null },
  "review": {
    "verdict": "WRONG",
    "answer": { "type": "ENTRY", "species_key": "fish", "entry_id": "trichodina", "name": "车轮虫" },
    "reviewer_origin": "COMPANY", "reviewer_name": "李四", "reviewed_at": "2026-12-05T09:00:00Z" },
  "caps": { "retry": true, "review": true } }
```

- `origin`：`MINIAPP` | `ADMIN_WEB`。
- `state` 与 `state_label`：`QUEUED` 排队中、`RUNNING` 识别中、`SUCCEEDED` 已完成、`FAILED_BEFORE_ATTEMPT` 识别失败、`UNKNOWN` 结果未知、`INVALID_RESULT` 识别失败（模型返回的内容不合格）。`QUEUED`/`RUNNING` 之外都是终态。`message` 是给用户看的一句话（失败原因或提示），终态成功时为空串。**排队/识别中也可能有 `message`**：主模型没成功、系统正自动换后备模型时，`state` 会从 `RUNNING` 回到 `QUEUED`，`message`=“第一次识别没有成功，正在换用备用模型再识别一次”；两端在等待状态下有 `message` 就显示它，继续轮询。
- `error_code`：只在识别进程被 AI 会员拒绝时有值，取 `KB_RECOGNITION_AI_NOT_ENTITLED`（没开通）/ `KB_RECOGNITION_AI_EXPIRED`（已到期）/ `KB_RECOGNITION_AI_QUOTA_EXHAUSTED`（本周额度用完）之一，两端按它判断是否给“去开通 / 续费 / 加量”入口，不要按 `message` 文字判断；其他情况（含普通失败）一律 `null`，库里其他内部错误码不对外。公司、我的、平台各口径都带这个键。
- `result`：只有 `SUCCEEDED` 才不是 null。
  - `outcome`：`CANDIDATES`（有 1～3 个候选）| `NO_MATCH`（库里没有匹配的，`no_match_reason` 有一句原因）| `UNCLEAR`（照片看不清或不像病害照片，`no_match_reason` 写建议）。
  - `image_kind`：`PHONE_PHOTO` | `MICROSCOPE` | `UNKNOWN`。
  - `likelihood`：`HIGH` 可能性较高 | `MEDIUM` 可能性中等 | `LOW` 可能性较低。
  - `thumb`：条目第一张图的缩略图文件名，走现有 `GET /knowledge/pathogen-media/{文件名}`；没有图为 null。
  - `detail_available`：条目现在是否还在知识库里（false 时只显示名字，不能点）。`koi` 候选而当前公司不是锦鲤公司时恒为 false，`thumb` 为 null。
  - `report_notice`：锦鲤候选里有国家规定须报告的二类动物疫病时给的黄框文字，否则 null。条件：候选里有 `species_key == "koi"` 且该条目在锦鲤病害库里带 `reportable` 标记（现为 `khv`、`svc`、`cev`、`aeromonas`，后端读资料得到）。原文（一字不改）：`疑似二类动物疫病：照片只能提示疑似，确诊须送检（如 PCR）。疑似时请先向当地农业农村主管部门报告，不要自行用药，不要转移鱼和水。` 带标记的候选里没有病毒类（`category == "virus"`）时去掉“（如 PCR）”，其余不变。**只在详情（3.2、3.4、3.5、3.6 的回包）里有文字，列表里恒为 null**；两端有文字就原样显示黄框，不自己判断。鱼类通用库（`species_key=fish`）的嗜水气单胞菌不出黄框。
  - 条目详情跳转：`species_key=fish` → 病原详情（用 `entry_id`）；`koi` → 锦鲤病害详情（用 `entry_id`；小程序 `/koi/disease/detail/index`，电脑后台用打包的锦鲤库预览）；其他 → 品种详情（`species_key` + `entry_id`）。
- `review`：没判过为 null。`reviewer_origin`：`COMPANY` | `PLATFORM`。同时有平台和公司的判断时，这里显示平台最新的那条。
- `caps.retry`：当前这个人能不能点“重新识别”；按公司类型判记录品种不能重新识别时为 false（`koi` 记录而当前公司不是锦鲤公司；锦鲤公司的非 `koi` 旧记录）。`caps.review`：能不能判对错（有权限且 `state=SUCCEEDED`）。
- `created_by.name` 对没有 `review` 权限的人、且不是自己发起的记录，仍然返回姓名（同塘同事可见）。不返回手机号。
- 平台超管看到的 Job 多一个字段 `"model": "qwen3.8-flash"`；公司的人看不到这个字段。

## 5 轮询

发起或重新识别后，两端对 `GET /kb-recognition-jobs/{id}` 轮询：前 60 秒每 1 秒，之后每 3 秒，满 180 秒停止并提示“仍在识别，可稍后在识别记录里查看”。离开页面即停。

## 6 nginx 路由（两层都要加）

`/kb-recognition/config`、`/kb-recognition-jobs`、`/kb-recognition-jobs/{id}`、`/kb-recognition-jobs/{id}/retry`、`/kb-recognition-jobs/{id}/reviews`。
