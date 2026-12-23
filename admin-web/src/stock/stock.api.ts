// 平台“进出库”接口（只平台超级管理员）：类型、路径、错误文字。路径前缀 /stock，写接口都带 Idempotency-Key。
// 约定见 docs/plans/DEVICE_STOCK_STEP1_PLAN_20261221.md “接口约定”。
import { adminApi } from '../api'
import { requestStockDocumentBlob } from '../api/http'
import { reasonOf } from '../useCommand'
import { createDemoStockTransport } from './stock.demo'

export type Kind = 'BOX' | 'PROBE' | 'CAMERA' | 'PART'
/** 两位小数的字符串；null = 没填，不是 0。 */
export type Money = string | null
export type Model = { model_id: string; kind: Kind; name: string; manufacturer: string; unit: string; status: 'ACTIVE' | 'DISABLED'; version: number; in_stock: string; shipped: string; damaged: number }
export type BundleItem = { model_id: string; quantity: string }
export type Alias = { text: string; model_id: string } | { text: string; bundle: BundleItem[] }
export type Models = { items: Model[]; aliases: Alias[]; recognition_enabled: boolean }
export type DeviceState = 'IN_STOCK' | 'SHIPPED' | 'DAMAGED' | 'SCRAPPED' | 'VOID'
export type Holder = { organization_id: string | null; customer_id: string | null; name: string }
export type Device = { device_code: string; model_id: string; model_name: string; kind: Kind; factory_serial: string | null; state: DeviceState; state_reason: string | null; holder: Holder | null; version: number }
export type Method = 'RETAIL' | 'CONTRACT' | 'REPLACE'
export type Change = { at: string; actor_name: string | null; action: string; reason: string | null; before: object | null; after: object | null }
export type DeviceDetail = Device & {
  receipt: { receipt_id: string; receipt_no: string; received_on: string; supplier: string | null; unit_price: Money } | null
  shipment: { shipment_id: string; shipment_no: string; shipped_on: string; method: Method; unit_price: Money } | null
  history: Change[]
}
export type DeviceAction = 'DAMAGE' | 'UNDO_DAMAGE' | 'SCRAP' | 'UNDO_SCRAP'

export type Purpose = 'RECEIPT' | 'SHIPMENT'
export type DocState = 'DRAFT' | 'QUEUED' | 'RUNNING' | 'READY' | 'FAILED' | 'USED' | 'DISCARDED'
export type RecognizedLine = { page_no: number; name: string; kind: Kind | 'OTHER' | null; manufacturer: string | null; quantity: string | null; unit: string | null; unit_price: Money; amount: Money; serials: string[] }
export type Recognized = {
  party_name: string | null; contact_name: string | null; phone: string | null
  contract_no: string | null; document_date: string | null; total_amount: Money
  lines: RecognizedLine[]
  /** 看不清的位置：'contract_no'、'lines.2.unit_price'。 */
  unclear: string[]
  pages: Array<{ file_no: number; page_no: number; ok: boolean }>
}
export type DocFile = { file_no: number; content_type: string; byte_size: number }
export type Doc = { document_id: string; purpose: Purpose; state: DocState; error_code: string | null; version: number; created_at: string; created_by_name: string | null; files: DocFile[] }
/** 待核对列表里的一份：带上识别出来的对方名称。 */
export type WaitingDoc = Doc & { party_name: string | null }
export type DocDetail = Doc & {
  recognized: Recognized | null
  used_by: Array<{ no: string; id: string; status: 'ACTIVE' | 'VOID'; lines: BundleItem[] }>
  duplicates: Array<{ reason: 'FILE' | 'CONTRACT'; no: string; id: string; on: string }>
}

type SlipRow = { contract_no: string | null; status: 'ACTIVE' | 'VOID'; version: number; summary: Array<{ model_name: string; quantity: string }>; lines_total: Money; /** 每行都填了单价 */ total_complete: boolean; /** 合同总金额 */ total_amount: Money }
type SlipMore = { note: string | null; document_id: string | null; void_reason: string | null; can_void: boolean; /** 挡着不能作废的设备编号、配件名称 */ void_blockers: string[] }
export type ReceiptRow = SlipRow & { receipt_id: string; receipt_no: string; received_on: string; supplier: string | null }
export type Receipt = ReceiptRow & SlipMore & { lines: Array<{ line_id: string; model_id: string; model_name: string; kind: Kind; quantity: string; unit_price: Money; device_codes: string[]; serials: string[] }> }
export type ShipmentRow = SlipRow & { shipment_id: string; shipment_no: string; shipped_on: string; holder: Holder; method: Method }
export type Shipment = ShipmentRow & SlipMore & { lines: Array<{ line_id: string; model_id: string; model_name: string; kind: Kind; device_code: string | null; quantity: string; unit_price: Money; replaces_code: string | null }> }

type SlipInput = { contract_no: string | null; total_amount: Money; note: string | null; document_id: string | null; aliases?: Alias[] }
export type ReceiptInput = SlipInput & { received_on: string; supplier: string | null; lines: Array<{ model_id: string; quantity: string; unit_price: Money; serials?: string[] }> }
export type Recipient = { organization_id: string } | { customer_id: string } | { customer: { name: string; phone: string | null } }
export type ShipmentLineInput = { device_code: string; unit_price: Money; replaces_code?: string | null } | { model_id: string; quantity: string; unit_price: Money }
export type ShipmentInput = SlipInput & { recipient: Recipient; method: Method; shipped_on: string; lines: ShipmentLineInput[] }
export type SlipPatch = { supplier?: string | null; contract_no?: string | null; total_amount?: Money; note?: string | null; document_id?: string; lines?: Array<{ line_id: string; unit_price: Money }> }
export type Customer = { customer_id: string; name: string; phone: string | null; organization_id: string | null; organization_name: string | null; device_count: number; version: number }
export type Company = { organization_id: string; name: string }
export type Page<T> = { items: T[]; next: string | null }
export type NewModel = { kind: Kind; name: string; manufacturer: string; unit: string }

export interface StockTransport {
  read<T>(path: string): Promise<T>
  /** 分页的旧接口：带下一页的游标。 */
  readPage<T>(path: string): Promise<{ data: T; nextCursor: string | null }>
  write<T>(path: string, method: 'POST' | 'PATCH', payload: Record<string, unknown>, idempotencyKey: string): Promise<T>
  file(path: string, signal?: AbortSignal): Promise<Blob>
}
const adminStockTransport: StockTransport = {
  read: path => adminApi.read(path),
  readPage: path => adminApi.readPage(path),
  write: (path, method, payload, idempotencyKey) => adminApi.mutate(path, method, payload, { idempotencyKey }),
  file: requestStockDocumentBlob,
}
let transport: StockTransport | null = null
/** 测试和样张：换成别的实现；传 null 恢复默认。 */
export function setStockTransport(next: StockTransport | null) { transport = next }
let demo: StockTransport | null = null
const current = () => transport ?? (adminApi.mode === 'demo' ? demo ??= createDemoStockTransport() : adminStockTransport)
export { createDemoStockTransport }

const ERRORS: Record<string, string> = {
  STOCK_MODEL_TAKEN: '已经有同名同厂家的型号',
  STOCK_MODEL_DISABLED: '有型号已停用，请换一个',
  STOCK_DEVICE_TAKEN: '有设备刚被出库或状态变了，请刷新后重选',
  STOCK_PART_SHORT: '配件库存不够',
  STOCK_RECEIPT_IN_USE: '这张单的设备已经出库或报损，不能作废',
  STOCK_SHIPMENT_IN_USE: '这张单里有设备已报废，不能作废',
  STOCK_CONTRACT_REQUIRED: '合同出库要填合同编号',
  STOCK_REPLACED_INVALID: '被换下的设备不是这位客户的已出库设备',
  STOCK_DOCUMENT_STATE: '这份单据的状态已经变了，请刷新',
  STOCK_DOCUMENT_LIMIT: '一份单据最多 10 个文件，每个不超过 8 MB',
  STOCK_DOCUMENT_TYPE: '只能上传照片（JPG、PNG）或 PDF',
  STOCK_RECOGNITION_OFF: '自动识别还没打开，请手工填写',
}
/** 后端没带中文时换成约定的文字；原因码和状态留着，useCommand 靠它们判断能不能重试。 */
const explained = <T,>(request: Promise<T>): Promise<T> => request.catch((error: unknown) => {
  const code = reasonOf(error), text = ERRORS[code]
  if (!text || error instanceof Error && /[一-龥]/.test(error.message)) throw error
  throw Object.assign(new Error(text), { reasonCode: code, status: (error as { status?: number }).status })
})

const seg = encodeURIComponent
const query = (params: Record<string, string | number | undefined>) => {
  const filled = Object.entries(params).filter(([, value]) => value !== undefined && value !== '').map(([key, value]) => [key, String(value)])
  return filled.length ? '?' + new URLSearchParams(filled) : ''
}
const read = <T,>(path: string) => explained(current().read<T>(path))
async function list<T extends { items: unknown[] }>(path: string): Promise<T> {
  const data = await read<T>(path)
  if (!Array.isArray(data?.items)) throw new Error('STOCK_RESPONSE_INVALID')
  return data
}
const post = <T,>(path: string, body: Record<string, unknown>, key: string) => explained(current().write<T>(path, 'POST', body, key))
const patch = <T,>(path: string, body: Record<string, unknown>, key: string) => explained(current().write<T>(path, 'PATCH', body, key))

/** 按页给的接口一直读到最后一页：搜索、排序、合计要用全部。 */
async function everyPage<T>(load: (after: string) => Promise<Page<T>>): Promise<T[]> {
  const items: T[] = [], cursors = new Set<string>()
  for (let after = '';;) {
    const page = await load(after)
    items.push(...page.items)
    if (!page.next) return items
    if (cursors.has(page.next)) throw new Error('STOCK_RESPONSE_INVALID')
    cursors.add(page.next)
    after = page.next
  }
}
const ALL = 500

export type DeviceFilter = { model_id?: string; state?: string; organization_id?: string; q?: string; after?: string; limit?: number }
export const stockApi = {
  models: () => list<Models>('/stock/models'),
  createModel: (body: NewModel, key: string) => post<Model>('/stock/models', body, key),
  updateModel: (id: string, body: { name?: string; manufacturer?: string; status?: Model['status']; expected_version: number }, key: string) => patch<Model>(`/stock/models/${seg(id)}`, body, key),
  adjustPart: (id: string, body: { delta: string; reason: string }, key: string) => post<Model>(`/stock/models/${seg(id)}/adjustments`, body, key),

  devices: (filter: DeviceFilter) => list<Page<Device>>('/stock/devices' + query(filter)),
  allDevices: () => everyPage(after => stockApi.devices({ after, limit: ALL })),
  device: (code: string) => read<DeviceDetail>(`/stock/devices/${seg(code)}`),
  updateDevice: (code: string, body: { factory_serial: string | null; expected_version: number }, key: string) => patch<DeviceDetail>(`/stock/devices/${seg(code)}`, body, key),
  deviceState: (code: string, body: { action: DeviceAction; reason: string; expected_version: number }, key: string) => post<DeviceDetail>(`/stock/devices/${seg(code)}/state`, body, key),

  receipts: (after?: string, contract_no?: string, limit?: number) => list<Page<ReceiptRow>>('/stock/receipts' + query({ after, contract_no, limit })),
  allReceipts: () => everyPage(after => stockApi.receipts(after, '', ALL)),
  receipt: (id: string) => read<Receipt>(`/stock/receipts/${seg(id)}`),
  createReceipt: (body: ReceiptInput, key: string) => post<Receipt>('/stock/receipts', body, key),
  updateReceipt: (id: string, body: SlipPatch & { expected_version: number }, key: string) => patch<Receipt>(`/stock/receipts/${seg(id)}`, body, key),
  voidReceipt: (id: string, body: { reason: string; expected_version: number }, key: string) => post<Receipt>(`/stock/receipts/${seg(id)}/void`, body, key),

  shipments: (after?: string, contract_no?: string, limit?: number) => list<Page<ShipmentRow>>('/stock/shipments' + query({ after, contract_no, limit })),
  allShipments: () => everyPage(after => stockApi.shipments(after, '', ALL)),
  shipment: (id: string) => read<Shipment>(`/stock/shipments/${seg(id)}`),
  createShipment: (body: ShipmentInput, key: string) => post<Shipment>('/stock/shipments', body, key),
  updateShipment: (id: string, body: SlipPatch & { expected_version: number }, key: string) => patch<Shipment>(`/stock/shipments/${seg(id)}`, body, key),
  voidShipment: (id: string, body: { reason: string; expected_version: number }, key: string) => post<Shipment>(`/stock/shipments/${seg(id)}/void`, body, key),

  customers: async () => (await list<{ items: Customer[] }>('/stock/customers')).items,
  updateCustomer: (id: string, body: { name?: string; phone?: string | null; organization_id?: string; expected_version: number }, key: string) => patch<Customer>(`/stock/customers/${seg(id)}`, body, key),

  documents: async (purpose: Purpose) => (await list<{ items: WaitingDoc[] }>('/stock/documents' + query({ purpose }))).items,
  document: (id: string) => read<DocDetail>(`/stock/documents/${seg(id)}`),
  createDocument: (purpose: Purpose, key: string) => post<Doc>('/stock/documents', { purpose }, key),
  addFile: (id: string, body: { file_no: number; content_type: string; content_base64: string }, key: string) => post<Doc>(`/stock/documents/${seg(id)}/files`, body, key),
  documentStep: (id: string, step: 'submit' | 'retry' | 'discard', expected_version: number, key: string) => post<Doc>(`/stock/documents/${seg(id)}/${step}`, { expected_version }, key),
  documentFile: (id: string, fileNo: number, signal?: AbortSignal) => explained(current().file(`/stock/documents/${seg(id)}/files/${fileNo}`, signal)),

  /** 能出库的公司：现有的公司列表里在用的。 */
  async companies(): Promise<Company[]> {
    const found = new Map<string, Company>(), cursors = new Set<string>()
    for (let cursor = '';;) {
      const { data, nextCursor } = await explained(current().readPage<Array<Company & { status?: string }>>('/organizations' + query({ status: 'ACTIVE', limit: 200, cursor })))
      if (!Array.isArray(data) || nextCursor && cursors.has(nextCursor)) throw new Error('STOCK_RESPONSE_INVALID')
      for (const { organization_id, name, status } of data) if (status === 'ACTIVE' && organization_id && name) found.set(organization_id, { organization_id, name })
      if (!nextCursor) return [...found.values()]
      cursors.add(nextCursor)
      cursor = nextCursor
    }
  },
}

/* —— 叫法 —— */
export const KINDS: Record<Kind, string> = { BOX: '盒子', PROBE: '探头', CAMERA: '摄像头', PART: '配件' }
export const STATES: Record<DeviceState, string> = { IN_STOCK: '在库', SHIPPED: '已出库', DAMAGED: '报损', SCRAPPED: '报废', VOID: '作废' }
export const METHODS: Record<Method, string> = { RETAIL: '零售', CONTRACT: '合同', REPLACE: '换新' }
export const isDevice = (kind: Kind) => kind !== 'PART'
/** 列表和单子上的钱：有合同总金额就写它，没有才写各行加起来的。 */
export const slipTotal = (contract: Money, lines: Money, complete: boolean): { label: string; amount: Money } => contract !== null ? { label: '合同', amount: contract } : { label: complete || lines === null ? '' : '已填部分合计', amount: lines }
