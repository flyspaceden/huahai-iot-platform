# 长列表统一做法：翻页、筛选、排序（2026-12-23）

后台和小程序里会越积越长的列表，原来一次全铺在页面上。这次统一改成：能搜、能筛、能排序、分批看。大屏没有改。

以后新做列表照本文来，不要再各写一套。

## 一、后台网页

- 每页默认 20 条，可以换 10 / 20 / 50；换过的条数记在本机，下次还用。
- 列表上面一行：搜索、最常用的一两个筛选、排序；选了什么显示成可以点掉的小标签。
- 不超过 5 条时不出现工具条，只有一页时不出现翻页条。
- 默认顺序：要处理的在前，或最新的在前。
- 换页、换筛选不会丢掉已勾选的和填了一半的；“全选”按钮写明选的是几个。
- 换公司、换基地时从头开始，旧数据不留在屏幕上；没有权限了，已经读到的内容也收回。
- 名字按里面的数字大小排：9号塘在 10号塘 前面，中文数字也认（二组在十组前面）。
- 一页里有几张大表时分成标签，一次只看一张，没点开的不去读（农事页面用 `admin-web/src/FarmLists.tsx` 的 `FarmTabs` 加 `FarmPanel`）。
- 一行里操作多的，只留最常用的一个，其余收进“更多”（`admin-web/src/MoreMenu.tsx`），行高不被按钮撑开。
- 只有一种可选的筛选不显示；选了基地，塘口下拉只列这个基地的。
- 手机宽度（不超过 640 像素）默认一页 10 条，两个以上的下拉收进“筛选”按钮；普通宽度的抽屉和弹窗里，翻页条只占一行。

部件在 `admin-web/src/design/`：

| 部件 | 什么时候用 |
|---|---|
| `useListView` | 数据已经全部读到网页里：在网页里搜、筛、排、分页 |
| `useServerList` + `farmPage`（`admin-web/src/farmList.ts`） | 数据会一直涨：每翻一页向后端要一页 |
| `ListFrame` | 把工具条、内容、翻页条、读取中 / 没读出来 / 没有数据画在一起 |

名字排序用 `compareValues`，不要用 `localeCompare`。基地、管理组、塘口在读到公司资料时已经排好（`admin-web/src/farmPlaces.ts` 的 `orderPlaces`），塘口下拉用 `placeNames`（重名的塘带上基地名），其他“编号 → 名称”的下拉用 `optionsByName`。筛选的选项要跟着别的筛选变时，`useServerList` 的 `options` 写成函数。

`list.rows` 是眼前这一页，`list.matched` 是符合条件的全部。导出、合计、全选用 `matched`，不要用 `rows`。

## 二、小程序

- 先出 20 条（照片 30 张），往下滑自动接着加载，不用页码；看过四十多条后右下角出现“回到顶部”。
- 上面一行：搜索、筛选、排序；条件从底部弹出来选。不超过 8 条时不出现。
- 从详情返回，停在原来的位置、条数和条件。
- 一页里有几个长列表时分成标签，或者只露最近几条加“查看全部”。
- 只有一种可选的筛选不显示；确实要显示的（例如“日期不明”）在筛选上写 `single: true`。
- 名字按里面的数字大小排（中文数字也认），用 `services/list-view.js` 导出的 `compare`；有的手机系统不支持按中文和数字排序，不要直接用 `localeCompare`。
- 工作台、我的塘的塘卡是紧凑版：塘名、养殖情况、预警和主要读数；没有预警不写，没接探头只写一句，读数超过两小时没更新才标黄。探头名和精确时间进塘详情看。

部件：`services/list-view.js`（`createList`）、`components/list-bar`、`components/list-foot`。

## 三、农事接口“按页码取”

请求带 `offset`（从 0 起）和 `limit`（1–200），可选 `sort=名字`（从小到大）或 `sort=-名字`（从大到小），返回 `items`、`total`、`has_more`，`next_cursor` 固定为 `null`。

- **不带 `offset` 的老请求还是游标读法**，字段一个不少，老网页、老小程序照常能用。只有三处内容和以前不同：
  - `/pond-board/units/{塘}`：牵涉到看不全的塘的记录，数量和备注返回空（原来会返回）。
  - `/pond-board`、`/device-board`：默认顺序里的名字按数字大小排（原来 10号塘 排在 9号塘 前面）。
  - `/pond-board/unreconciled-feeds`：最多给 2000 行（原来 200 行），多一个 `has_more`；一笔记录不会被拆成两半。
- `offset` 和 `cursor` 一起带会报 422；不认识的 `sort` 也报 422。
- `total` 只算当前账号看得到的。例外是 `/material-destination-summary`：分到过看不到的塘的那几条不给看，但算进 `total`，这一页有几条写在 `withheld` 里；按“还有剩 / 用超了”筛时它们不出现。
- 待复核里每条都写着是哪口塘：作业的塘、领料和分料给的塘、照片现在归的塘；撤销的按撤销前的算。领给管理组的料和退料单不写塘：退料是哪口塘退的要从原来的领料查，可能是看不到的塘。
- `日期` 指 `date_from`、`date_to`（`YYYY-MM-DD`，两头都含，按中国时间）。
- 牵涉到看不全的塘的记录（例如从没有权限的塘转来的）照样列出来，但数量和备注不返回，也不能用备注里的字搜到。
- 撤销了的作业和单据不进列表（一直如此）。

以下路径前面都有 `/api/iot/farm/v1/organizations/{公司}`，带 * 的是默认顺序。

| 接口 | 筛选 | 排序 |
|---|---|---|
| `/production/events` | `unit_id` `station_id` `event_type` 日期 `review_status` `q`（塘名、备注） | *`-occurred_at` `unit_name` `event_type` |
| `/batches` | `unit_id` `station_id` `species_id` `status` 日期（开始） `q`（批次号、品种） | *`-start_date` `end_date` `batch_code` |
| `/review-queue` | `unit_id` `record_kind` 日期 `q`（塘名、提交人） | *`received_at` `occurred_at` |
| `/discrepancies` | `status` `reason_code` 日期 | *`-created_at` `difference` |
| `/inventory/documents` | `document_type` `warehouse_id` `lot_id` 日期 `review_status` | *`-occurred_at` `document_type` |
| `/material-issues` `/material-allocations` | `unit_id` `group_id` `lot_id` 日期 | *`-occurred_at` `quantity_kg` |
| `/material-destination-summary` | `unit_id` `group_id` `lot_id` 日期 `unused`（`yes` 还有剩 / `over` 用超了） | *`-occurred_at` `unused_kg` `issued_kg` |
| `/photos` | 原有的，加 `station_id` 日期（拍摄日） `q`（塘名、备注） | *`-created_at` `capture_at` |
| `/document-jobs` `/counting-jobs` | `state` | *`-created_at` |
| `/pond-board/units/{塘}` | `record_kind` 日期 `todo`（`reconcile` / `review`） | *`-occurred_at` |
| `/overview` | 原有的，加 `q`（塘名、编号；只筛塘卡，不影响顶上的合计） | *预警在前，再按塘名；`name` 只按塘名 |
| `/alerts` | `status` `unit_id` `station_id` `kind` `severity` 日期（开始） | 不传时严重的在前；`opened_at` `ended_at` |
| `/device-work-orders` | `status` `device_id` `unit_id` | 没处理完的在前 |
| `/quality-reports` | 原有的，加 `q` | *`-created_at` `date_to` `title` |
| `/lab-documents` | 原有的，加 `q` `expiry`（`expired` / `soon` 30 天内到期） | *`-created_at` `valid_until` `title` |
| `/report-standards` | `category` `q` | *`number` `title` `updated_at` |
| `/units/{塘}/planting-records` | `record_type` `include_voided` 日期 | `-occurred_at`，`limit` 最大 50 |
| `/units/{池}/koi/manual-readings` | `indicator` 日期 | `-measured_at` |
| `/koi/fish` | 原有的 | 默认按编号；`photo` `length` `birth_year` |

管理端（`/api/iot/admin/v1`）两个接口带 `limit`（最大 200）和 `offset`，正文仍是数组，总数在响应头 `X-Total-Count`：

| 接口 | 筛选 | 顺序 |
|---|---|---|
| `/audit-logs` | `organization_id` `station_id` `action` `result` `actor`（操作人编号） `q` 日期 `oldest_first` | 新的在前 |
| `/alerts`（安全事件） | `station_id` `severity`（可逗号分隔） `status` `q` | 待确认在前，同状态严重的在前；处理过的在后 |

没有列在这里的接口不认 `offset`。

`/overview` 按页取时，塘口读数只查眼前这一页的塘，返回里写明 `modules.telemetry.aggregation_basis = "PAGE_UNITS"`；170 口塘时从约 18 秒降到约 2 秒（本机假数据）。

## 四、上线顺序

2026-12-24 已上线：平台 `0a443b97`，小程序只传了开发版 `0.6.21-rc.20261223`。真机还没试过。

平台（后端和网页）先上线，小程序后上传。新小程序依赖上面的新参数，连着旧后端会读不出列表。没有数据库迁移，不改 nginx；回滚就是切回上一个版本。

## 五、还没做、要另外安排的

这些要改数据库函数（迁移），这次没有动：

- 安全事件不返回发生时间，页面上看不到是什么时候发生的。
- `/audit-logs`、安全事件每次请求都把整张表读出来再分页；现在几百条没问题，上万条会变慢。
- 数据接入的消息列表不能按时间、设备筛选（线上约 195 万条，要配索引一起做）。
- 会员用量明细的游标遇到同一时刻的多条会漏行；加入申请最多给 200 条。
- `farm.overview_iot` 系列函数每口塘都把整个基地的采集通道重算一遍：保险公司首页 70 口塘时要 30 秒，改成每个基地只算一次约 4 秒（本机试过，结果一致）。

这些只要改接口，不急：

- 保险公司的跨公司预警最多给 50 条，报告和检测资料各最多 100 份，没有“还有更多”的标志；记录和照片不能按时间筛。
- 采集设备、安装记录没有搜索和总数；日汇总一次给全。
- 设备中心出库时，每个型号只读前 500 台。
