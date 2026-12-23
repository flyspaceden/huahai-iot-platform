# 长列表统一做法：翻页、筛选、排序（2026-12-23）

后台和小程序里会越积越长的列表，原来一次全铺在页面上。这次统一改成：能搜、能筛、能排序、分批看。大屏没有改。

以后新做列表照本文来，不要再各写一套。

## 一、后台网页

- 每页默认 20 条，可以换 10 / 20 / 50；换过的条数记在本机，下次还用。
- 列表上面一行：搜索、最常用的一两个筛选、排序；选了什么显示成可以点掉的小标签。
- 不超过 5 条时不出现工具条，只有一页时不出现翻页条。
- 默认顺序：要处理的在前，或最新的在前。
- 换页、换筛选不会丢掉已勾选的和填了一半的；“全选”按钮写明选的是几个。
- 换公司、换基地时从头开始，旧数据不留在屏幕上。

部件在 `admin-web/src/design/`：

| 部件 | 什么时候用 |
|---|---|
| `useListView` | 数据已经全部读到网页里：在网页里搜、筛、排、分页 |
| `useServerList` + `farmPage`（`admin-web/src/farmList.ts`） | 数据会一直涨：每翻一页向后端要一页 |
| `ListFrame` | 把工具条、内容、翻页条、读取中 / 没读出来 / 没有数据画在一起 |

`list.rows` 是眼前这一页，`list.matched` 是符合条件的全部。导出、合计、全选用 `matched`，不要用 `rows`。

## 二、小程序

- 先出 20 条（照片 30 张），往下滑自动接着加载，不用页码；看过四十多条后右下角出现“回到顶部”。
- 上面一行：搜索、筛选、排序；条件从底部弹出来选。不超过 8 条时不出现。
- 从详情返回，停在原来的位置、条数和条件。
- 一页里有几个长列表时分成标签，或者只露最近几条加“查看全部”。

部件：`services/list-view.js`（`createList`）、`components/list-bar`、`components/list-foot`。

## 三、农事接口“按页码取”

请求带 `offset`（从 0 起）和 `limit`（1–200），可选 `sort=名字`（从小到大）或 `sort=-名字`（从大到小），返回 `items`、`total`、`has_more`，`next_cursor` 固定为 `null`。

- **不带 `offset` 的老请求和以前完全一样**，老网页、老小程序不受影响。
- `offset` 和 `cursor` 一起带会报 422；不认识的 `sort` 也报 422。
- `total` 只算当前账号看得到的。
- `日期` 指 `date_from`、`date_to`（`YYYY-MM-DD`，两头都含，按中国时间）。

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
| `/overview` | 原有的 | 预警在前，再按塘名 |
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
| `/audit-logs` | `organization_id` `station_id` `action` `result` `q` 日期 `oldest_first` | 新的在前 |
| `/alerts`（安全事件） | `station_id` `severity`（可逗号分隔） `status` `q` | 待确认在前，同状态严重的在前；处理过的在后 |

没有列在这里的接口不认 `offset`。

## 四、上线顺序

平台（后端和网页）先上线，小程序后上传。新小程序依赖上面的新参数，连着旧后端会读不出列表。没有数据库迁移，不改 nginx；回滚就是切回上一个版本。

## 五、还没做、要另外安排的

这些要改数据库函数（迁移），这次没有动：

- 安全事件不返回发生时间，页面上看不到是什么时候发生的。
- `/audit-logs`、安全事件每次请求都把整张表读出来再分页；现在几百条没问题，上万条会变慢。
- 数据接入的消息列表不能按时间、设备筛选（线上约 195 万条，要配索引一起做）。
- 会员用量明细的游标遇到同一时刻的多条会漏行；加入申请最多给 200 条。

这些只要改接口，不急：

- 保险公司的跨公司预警最多给 50 条，报告和检测资料各最多 100 份，没有“还有更多”的标志；记录和照片不能按时间筛。
- 采集设备、安装记录没有搜索和总数；日汇总一次给全。
- 设备中心出库时，每个型号只读前 500 台。
