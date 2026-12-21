// 核对页的规则（纯函数）：单据上的行对到型号、标出要人看的地方、挑设备、对收货方、算还没进或没出的数量。
import { isZero, quantityText, readMoney, readQuantity, smaller, subtract, sumLines, sumMoney, times, toHundredths } from './money'
import { isDevice, type Alias, type BundleItem, type Company, type Customer, type Device, type Kind, type Model, type Money, type Purpose, type Receipt, type ReceiptInput, type Recognized, type RecognizedLine, type Shipment, type ShipmentLineInput } from './stock.api'

export type ModelDraft = { kind: Kind | ''; name: string; manufacturer: string; unit: string }
/** 这一行是什么：还没定、不计入库存、已有型号、新型号、一套。 */
export type Target = { type: 'UNSET' } | { type: 'SKIP' } | { type: 'MODEL'; model_id: string } | { type: 'NEW'; model: ModelDraft } | { type: 'BUNDLE'; items: BundleItem[] }
export type Pin = { code: string; model_id: string }
export type Line = {
  key: string
  /** 单据上的原样；手工加的行是 null。 */
  source: RecognizedLine | null
  /** 在识别结果里是第几行，用来找“看不清”的标记。 */
  index: number
  target: Target
  /** 系统自己对上的，和人选的不一样时要记住人选的。 */
  auto: Target
  quantity: string
  unit_price: string
  serials: string
  /** 出库：人指定的、人换掉的设备，和换下的旧设备。 */
  pinned: Pin[]
  excluded: string[]
  replaces: Record<string, string>
  /** 换新：新设备没了、要重新选的旧设备。 */
  unpaired: string[]
  /** “再进 / 再出一批”时从套装里拆出来的，不拿单据上这一行的写法和价钱去比。 */
  split: boolean
  /** 人改过的项不再标黄。 */
  touched: string[]
}
export type Issue = { path: string; text: string; /** 不改就不能确认 */ stop: boolean }
export const MAX_LINES = 50, MAX_DEVICES = 500
/** 各项最多几个字，和接口一致；单据上读出来的超长时不截掉，标出来让人改短。 */
export const LIMITS = { name: 128, contract_no: 64, unit: 16, serial: 64, phone: 32, reason: 200, note: 500, search: 64 }
/** 超长时的一句话；没超长是空。 */
export const tooLong = (text: string, limit: number) => Array.from(text.trim()).length > limit ? `太长了，最多 ${limit} 个字` : ''

/** 去空格、全半角统一、不分大小写。 */
export const plain = (text: string | null | undefined) => (text ?? '').normalize('NFKC').replace(/\s/g, '').toLowerCase()
const byId = (models: Model[], id: string) => models.find(model => model.model_id === id)
const UNITS: Record<Kind, string> = { BOX: '台', PROBE: '只', CAMERA: '台', PART: '' }

/* —— 型号 —— */
/** 停用的型号不能再进货；还有存货的能出库。 */
export const usable = (model: Model, purpose: Purpose) => model.status === 'ACTIVE' || purpose === 'SHIPMENT' && !isZero(model.in_stock)
/** 先按记住的写法，再按“名称 + 厂家”；不能用的型号不算对上。 */
export function matchTarget(source: RecognizedLine, models: Model[], aliases: Alias[], purpose: Purpose): Target {
  const active = models.filter(model => usable(model, purpose)), name = plain(source.name), maker = plain(source.manufacturer)
  const alias = aliases.find(item => plain(item.text) === name)
  if (alias && 'bundle' in alias && alias.bundle.every(item => byId(active, item.model_id))) return { type: 'BUNDLE', items: alias.bundle }
  if (alias && 'model_id' in alias && byId(active, alias.model_id)) return { type: 'MODEL', model_id: alias.model_id }
  if (source.kind === 'OTHER') return { type: 'SKIP' }
  const named = active.filter(model => plain(model.name) === name)
  // 单据没写厂家时，同名的只有一个才算对上
  const found = maker ? named.filter(model => plain(model.manufacturer) === maker) : named
  return found.length === 1 ? { type: 'MODEL', model_id: found[0].model_id } : { type: 'UNSET' }
}
/** 用单据上的写法预填一个新型号。 */
export function suggestModel(source: RecognizedLine | null): ModelDraft {
  const kind = source?.kind && source.kind !== 'OTHER' ? source.kind : ''
  return { kind, name: source?.name.trim() ?? '', manufacturer: source?.manufacturer?.trim() ?? '', unit: source?.unit?.trim() || (kind && UNITS[kind]) }
}
export const unitOf = (kind: Kind | '') => kind ? UNITS[kind] : ''

let manual = 0
export function blankLine(target: Target = { type: 'UNSET' }): Line {
  manual += 1
  return { key: `m${manual}`, source: null, index: -1, target, auto: target, quantity: '1', unit_price: '', serials: '', pinned: [], excluded: [], replaces: {}, unpaired: [], split: false, touched: [] }
}
export function linesFrom(recognized: Recognized | null, models: Model[], aliases: Alias[], purpose: Purpose): Line[] {
  return (recognized?.lines ?? []).map((source, index) => {
    const target = matchTarget(source, models, aliases, purpose)
    return { ...blankLine(target), key: `r${index}`, source, index, quantity: source.quantity === null ? '' : quantityText(source.quantity), unit_price: source.unit_price ?? '', serials: source.serials.join('\n') }
  })
}
/** 作废重录：照原来那张单填好。出库的还是先挑原来那几台，换下的旧设备也照旧。 */
export function linesOf(slip: Receipt | Shipment): Line[] {
  if ('receipt_id' in slip) return slip.lines.map(line => ({ ...blankLine({ type: 'MODEL', model_id: line.model_id }), quantity: quantityText(line.quantity), unit_price: line.unit_price ?? '', serials: line.serials.join('\n') }))
  const found = new Map<string, Line>()
  for (const { model_id, unit_price, quantity, device_code, replaces_code } of slip.lines) {
    const id = `${model_id}|${unit_price}`, line = found.get(id) ?? { ...blankLine({ type: 'MODEL', model_id }), quantity: '0', unit_price: unit_price ?? '' }
    found.set(id, {
      ...line, quantity: quantityText(sumMoney([line.quantity, quantity])),
      pinned: device_code ? [...line.pinned, { code: device_code, model_id }] : line.pinned,
      replaces: device_code && replaces_code ? { ...line.replaces, [device_code]: replaces_code } : line.replaces,
    })
  }
  return [...found.values()]
}
/** 改一行。单据上写法一样、人没单独改过的行一起改：选了什么跟着选，新型号和一套里的内容也跟着填。 */
export function editLine(lines: Line[], key: string, change: Partial<Line>, field = ''): Line[] {
  const edited = lines.find(line => line.key === key), name = plain(edited?.source?.name), { target } = change
  const follows = (line: Line) => {
    if (!edited || !target || !name || edited.split || line.split || line.touched.includes('target') || plain(line.source?.name) !== name) return false
    // 同名不同厂家的，新型号各填各的
    if (target.type === 'NEW' && plain(line.source?.manufacturer) !== plain(edited.source?.manufacturer)) return false
    return line.target.type === 'UNSET' || line.target.type === target.type && edited.target.type === target.type && (target.type === 'NEW' || target.type === 'BUNDLE')
  }
  return lines.map(line => line.key === key ? { ...line, ...change, touched: field ? [...line.touched, field] : line.touched } : follows(line) ? { ...line, target: target! } : line)
}

/** 一行拆成的型号和数量；套装按套数展开。数量没填好的返回空。 */
export function needs(line: Line, models: Model[]): BundleItem[] {
  if (line.target.type === 'MODEL') {
    const model = byId(models, line.target.model_id), quantity = model && readQuantity(line.quantity, isDevice(model.kind))
    return model && quantity ? [{ model_id: model.model_id, quantity }] : []
  }
  const sets = readQuantity(line.quantity, true)
  if (line.target.type !== 'BUNDLE' || !sets) return []
  const total = new Map<string, string>()
  for (const item of line.target.items) {
    const model = byId(models, item.model_id), each = model && readQuantity(item.quantity, isDevice(model.kind))
    if (each) total.set(item.model_id, quantityText(sumMoney([total.get(item.model_id) ?? '0', times(sets, each)])))
  }
  return [...total].map(([model_id, quantity]) => ({ model_id, quantity }))
}
/** 这张进货单会生成几个编号。 */
export function codeCount(lines: Line[], models: Model[]): number {
  let count = 0
  for (const line of lines) {
    if (line.target.type === 'NEW') count += line.target.model.kind && isDevice(line.target.model.kind) ? Number(readQuantity(line.quantity, true) ?? 0) : 0
    else for (const need of needs(line, models)) if (isDevice(byId(models, need.model_id)!.kind)) count += Number(need.quantity)
  }
  return count
}
/** 一套的钱：数量没改就用单据上的金额，改了按“套数 × 单价”；都没有是 null。 */
function bundleAmount(line: Line): Money {
  const unchanged = line.source?.quantity && toHundredths(line.source.quantity) === toHundredths(line.quantity)
  return unchanged && line.source?.amount || sumLines([line]).total
}
/** 核对页的合计。picks：出库按真能出的数量算；一套没配齐就算不出钱。 */
export function reviewTotal(lines: Line[], models: Model[], picks?: ReadonlyMap<string, Picked[]>): { total: Money; complete: boolean } {
  return sumLines(lines.filter(line => line.target.type !== 'SKIP').map(line => {
    const picked = picks?.get(line.key) ?? []
    if (line.target.type === 'BUNDLE') return { quantity: '1', unit_price: needs(line, models).length && picked.every(pick => isZero(pick.short)) ? bundleAmount(line) : null }
    if (line.target.type === 'UNSET') return { quantity: '', unit_price: null }
    return { quantity: picks ? picked[0]?.quantity ?? '' : line.quantity, unit_price: line.unit_price }
  }))
}

/* —— 标黄 —— */
export type Header = { party: string; contract_no: string; total_amount: string; touched: string[] }
const amountOf = (line: Line) => {
  if (line.target.type === 'BUNDLE') return bundleAmount(line)
  if (line.source && line.target.type === 'SKIP') return line.source.amount ?? sumLines([{ quantity: line.source.quantity ?? '', unit_price: line.source.unit_price }]).total
  return sumLines([line]).total
}
/** 要人看的地方，按页面从上到下排。stop 的不改就不能确认。 */
export function findIssues(header: Header, lines: Line[], models: Model[], recognized: Recognized | null, purpose: Purpose): Issue[] {
  const issues: Issue[] = [], add = (path: string, text: string, stop = false) => { if (!issues.some(issue => issue.path === path)) issues.push({ path, text, stop }) }
  const unclear = new Set(recognized?.unclear), read = recognized !== null
  const hasPrices = lines.some(line => line.source?.unit_price || line.source?.amount)
  const head = (path: string, value: string, expected = true) => {
    if (!read || header.touched.includes(path)) return
    const mark = path === 'party' ? 'party_name' : path
    if (unclear.has(mark)) add(path, '看不清')
    else if (expected && !value.trim()) add(path, '没读到')
  }
  for (const [path, value, limit] of [['party', header.party, LIMITS.name], ['contract_no', header.contract_no, LIMITS.contract_no]] as const) {
    const long = tooLong(value, limit)
    if (long) add(path, long, true)
    head(path, value)
  }
  if (readMoney(header.total_amount) === undefined) add('total_amount', '金额写得不对', true)
  head('total_amount', header.total_amount, hasPrices)

  const lost = recognized?.pages.filter(page => !page.ok).map(page => page.page_no) ?? []
  if (lost.length) add('pages', `第 ${lost.join('、')} 页没读出来，请对照原图补上`)
  if (unclear.has('lines')) add('lines', '这张单行数太多，没有读全，请对照原图补齐')

  const rows = purpose === 'RECEIPT' ? receiptLines(lines, models).length : 0
  if (rows > MAX_LINES) add('count', `一张单最多 ${MAX_LINES} 行，现在 ${rows} 行，请分成两张`, true)

  const drafts = new Map<string, ModelDraft>()
  for (const line of lines) {
    const { key, source, target } = line, at = (field: string) => `${key}.${field}`
    if (target.type === 'SKIP') continue
    const blurred = (field: string, touched = field) => source !== null && unclear.has(`lines.${line.index}.${field}`) && !line.touched.includes(touched)
    const model = target.type === 'MODEL' ? byId(models, target.model_id) : undefined
    const kind = target.type === 'NEW' ? target.model.kind : model?.kind

    if (target.type === 'UNSET') add(at('target'), blurred('name', 'target') ? '品名看不清，选一个型号' : '选一个型号', true)
    else if (target.type === 'NEW' && !(target.model.kind && target.model.name.trim() && target.model.unit.trim())) add(at('target'), '新型号要填类别、名称和单位', true)
    else if (target.type === 'NEW' && differs(drafts, target.model)) add(at('target'), '和上面同名的新型号，类别、单位要一样', true)
    else if (target.type === 'NEW' && (tooLong(target.model.name, LIMITS.name) || tooLong(target.model.manufacturer, LIMITS.name) || tooLong(target.model.unit, LIMITS.unit))) add(at('target'), `名称、厂家最多 ${LIMITS.name} 个字，单位最多 ${LIMITS.unit} 个字`, true)
    else if (target.type === 'BUNDLE' && (!target.items.length || target.items.some(item => { const part = byId(models, item.model_id); return !part || !readQuantity(item.quantity, isDevice(part.kind)) }))) add(at('target'), '填一套里有哪些、各几个', true)
    else if (blurred('name', 'target')) add(at('target'), '看不清')
    else if (model && source && !line.split && !line.touched.includes('target') && JSON.stringify(target) === JSON.stringify(line.auto)) {
      const written = plain(source.manufacturer), maker = plain(model.manufacturer)
      if (blurred('manufacturer', 'target')) add(at('target'), '厂家看不清')
      else if (written && !written.includes(maker) && !maker.includes(written)) add(at('target'), `单据上的厂家是“${source.manufacturer!.trim()}”`)
    }

    const quantity = readQuantity(line.quantity, target.type === 'BUNDLE' || !!kind && isDevice(kind))
    if (!line.quantity.trim()) add(at('quantity'), blurred('quantity') ? '看不清' : '填数量', true)
    else if (!quantity) add(at('quantity'), '数量写得不对', true)
    else if (kind && isDevice(kind) && Number(quantity) > MAX_DEVICES) add(at('quantity'), `一行最多 ${MAX_DEVICES} 台`, true)
    else if (target.type === 'BUNDLE' && needs(line, models).some(need => isDevice(byId(models, need.model_id)!.kind) && Number(need.quantity) > MAX_DEVICES)) add(at('quantity'), `展开后一种最多 ${MAX_DEVICES} 台`, true)
    else if (blurred('quantity')) add(at('quantity'), '看不清')
    else if (target.type === 'BUNDLE' && source?.amount && line.unit_price.trim()) {
      const total = sumLines([line]).total
      if (total !== null && toHundredths(total) !== toHundredths(source.amount)) add(at('quantity'), `乘出来 ${total}，单据写 ${source.amount}`)
    }

    if (target.type !== 'BUNDLE') {
      if (readMoney(line.unit_price) === undefined) add(at('unit_price'), '金额写得不对', true)
      else if (blurred('unit_price')) add(at('unit_price'), '看不清')
      else if (source && !line.split && hasPrices && !line.unit_price.trim() && !line.touched.includes('unit_price')) add(at('unit_price'), '没读到')
      else if (source?.amount && quantity && line.unit_price.trim()) {
        const total = sumLines([{ quantity, unit_price: line.unit_price }]).total!
        if (toHundredths(total) !== toHundredths(source.amount)) add(at('unit_price'), `乘出来 ${total}，单据写 ${source.amount}`)
      }
      if (purpose === 'RECEIPT' && kind && isDevice(kind) && quantity) {
        const serials = readSerials(line.serials)
        if (serials.length > Number(quantity)) add(at('serials'), `序列号有 ${serials.length} 个，比数量多`, true)
        else if (new Set(serials).size < serials.length) add(at('serials'), '序列号有重复', true)
        else if (serials.some(serial => tooLong(serial, LIMITS.serial))) add(at('serials'), `一个序列号最多 ${LIMITS.serial} 个字`, true)
        else if (blurred('serials')) add(at('serials'), '看不清')
      }
    }
  }
  const total = toHundredths(header.total_amount), amounts = lines.map(amountOf)
  if (read && total !== null && amounts.length && amounts.every(amount => amount !== null)) {
    const sum = sumMoney(amounts as string[])
    if (toHundredths(sum) !== total) add('total_amount', `各行加起来 ${sum}`)
  }
  return issues
}
/** 同一个新型号填了两种类别或单位。 */
function differs(drafts: Map<string, ModelDraft>, model: ModelDraft): boolean {
  const first = drafts.get(modelKey(model))
  if (!first) drafts.set(modelKey(model), model)
  return !!first && (first.kind !== model.kind || plain(first.unit) !== plain(model.unit))
}
export const readSerials = (text: string) => text.split(/[\n,，、;；]+/).map(item => item.trim()).filter(Boolean)

/* —— 提交的内容 —— */
/** 进货明细；新型号要先用 settleModel 换成建好的，没换的编号是空的。 */
export function receiptLines(lines: Line[], models: Model[]): ReceiptInput['lines'] {
  return lines.flatMap((line): ReceiptInput['lines'] => {
    if (line.target.type === 'BUNDLE') return needs(line, models).map(need => ({ ...need, unit_price: null }))
    if (line.target.type !== 'MODEL' && line.target.type !== 'NEW') return []
    const { target } = line, model_id = target.type === 'NEW' ? '' : target.model_id
    const kind = target.type === 'NEW' ? target.model.kind : byId(models, target.model_id)?.kind, device = !!kind && isDevice(kind), serials = device ? readSerials(line.serials) : []
    return [{ model_id, quantity: readQuantity(line.quantity, device) ?? '', unit_price: readMoney(line.unit_price) ?? null, ...(serials.length ? { serials } : {}) }]
  })
}
export const modelKey = (model: ModelDraft) => `${plain(model.name)}|${plain(model.manufacturer)}`
/** 新型号建好了：填的是它的行都换成已有型号。 */
export const settleModel = (lines: Line[], draft: ModelDraft, model_id: string): Line[] => lines.map(line => line.target.type === 'NEW' && modelKey(line.target.model) === modelKey(draft) ? { ...line, target: { type: 'MODEL', model_id } } : line)
/** 人这次选的、和系统自己对的不一样：记住，下次同样的写法自动对上。 */
export function learned(lines: Line[]): Alias[] {
  const found = new Map<string, Alias>()
  for (const { source, target, auto, split } of lines) {
    // 写法太长的不记，下次再选；套装拆出来的不能改掉记住的套装
    if (split || !source?.name.trim() || tooLong(source.name, LIMITS.name) || JSON.stringify(target) === JSON.stringify(auto)) continue
    const text = source.name.trim()
    if (target.type === 'BUNDLE') found.set(plain(text), { text, bundle: target.items.map(item => ({ ...item, quantity: readQuantity(item.quantity, false) ?? item.quantity })) })
    else if (target.type === 'MODEL') found.set(plain(text), { text, model_id: target.model_id })
  }
  return [...found.values()]
}

/* —— 出库挑设备 —— */
/** 某个型号在库的编号，从小到大；complete：已经全读出来了。 */
export type Stock = ReadonlyMap<string, { codes: string[]; complete: boolean }>
export type Picked = { model_id: string; device: boolean; codes: string[]; /** 配件出多少 */ quantity: string; /** 还差多少，'0' 表示够 */ short: string }
/** 这一行里人指定、还在库、没超过数量的。 */
const pinnedCodes = (line: Line, need: BundleItem, stock: Stock) => {
  const have = stock.get(need.model_id)
  return line.pinned.filter(pin => pin.model_id === need.model_id && (!have?.complete || have.codes.includes(pin.code))).map(pin => pin.code).slice(0, Number(need.quantity))
}
/** 人指定的（扫进来的、重录带来的）里已经不在库的：系统会拿别的补上，要让人知道。 */
export const goneCodes = (line: Line, models: Model[], stock: Stock) => {
  const wanted = new Set(needs(line, models).map(need => need.model_id))
  return line.pinned.filter(pin => { const have = stock.get(pin.model_id); return wanted.has(pin.model_id) && have?.complete && !have.codes.includes(pin.code) }).map(pin => pin.code)
}
/** 换新：旧设备已经不在这位客户手里的，不再配着，记下来让人重选。 */
export const dropReplaced = (lines: Line[], held: ReadonlySet<string>): Line[] => lines.map(line => {
  const lost = Object.values(line.replaces).filter(down => down && !held.has(down))
  return lost.length ? { ...line, replaces: Object.fromEntries(Object.entries(line.replaces).filter(([, down]) => !lost.includes(down))), unpaired: [...line.unpaired, ...lost] } : line
})
/** 先留住人指定的，再按编号从小到大补齐；不够就先出有的，写明差几台。 */
export function pickDevices(lines: Line[], models: Model[], stock: Stock): Map<string, Picked[]> {
  const taken = new Set(lines.flatMap(line => needs(line, models).flatMap(need => pinnedCodes(line, need, stock))))
  const parts = new Map<string, string>()
  return new Map(lines.map(line => [line.key, needs(line, models).map((need): Picked => {
    const model = byId(models, need.model_id)!
    if (!isDevice(model.kind)) {
      const left = parts.get(need.model_id) ?? model.in_stock, quantity = quantityText(smaller(need.quantity, left))
      parts.set(need.model_id, subtract(left, quantity))
      return { model_id: need.model_id, device: false, codes: [], quantity, short: subtract(need.quantity, quantity) }
    }
    const wanted = Number(need.quantity), codes = pinnedCodes(line, need, stock)
    for (const code of stock.get(need.model_id)?.codes ?? []) {
      if (codes.length >= wanted) break
      if (taken.has(code) || line.excluded.includes(code)) continue
      codes.push(code)
      taken.add(code)
    }
    return { model_id: need.model_id, device: true, codes: codes.sort(byCode), quantity: String(codes.length), short: String(wanted - codes.length) }
  })]))
}
const byCode = (a: string, b: string) => a.localeCompare(b, 'en', { numeric: true })

/** 扫到一台：先放进这种型号还有空位的行（一套里的也算），顶掉系统挑的；都满了才多出一台。 */
export function addDevice(lines: Line[], device: Pick<Device, 'device_code' | 'model_id'>, models: Model[], stock: Stock): Line[] {
  const { device_code: code, model_id } = device
  const needOf = (line: Line) => needs(line, models).find(need => need.model_id === model_id)
  const pinnedIn = (line: Line) => { const need = needOf(line); return need ? pinnedCodes(line, need, stock) : [] }
  if (lines.some(line => pinnedIn(line).includes(code))) return lines
  // 以前指定过、现在用不上的先去掉，免得占着位置
  const put = (line: Line, quantity = line.quantity): Line => {
    const held = pinnedIn(line)
    return { ...line, quantity, pinned: [...line.pinned.filter(pin => pin.model_id !== model_id || held.includes(pin.code)), { code, model_id }], excluded: line.excluded.filter(item => item !== code) }
  }
  const free = lines.find(line => { const need = needOf(line); return need && pinnedIn(line).length < Number(need.quantity) })
  if (free) return lines.map(line => line === free ? put(line) : line)
  const full = lines.find(line => line.target.type === 'MODEL' && line.target.model_id === model_id)
  if (full) return lines.map(line => line === full ? put(line, String(pinnedIn(line).length + 1)) : line)
  return [...lines, put(blankLine({ type: 'MODEL', model_id }))]
}
/** 去掉一台：系统挑的换下一台；全是人扫进来的就少出一台。 */
export function dropDevice(lines: Line[], key: string, code: string): Line[] {
  return lines.flatMap(line => {
    if (line.key !== key) return [line]
    const scanned = line.pinned.some(pin => pin.code === code), all = scanned && line.target.type === 'MODEL' && line.pinned.length === Number(line.quantity)
    if (all && line.pinned.length === 1 && !line.source) return []
    return [{ ...line, pinned: line.pinned.filter(pin => pin.code !== code), excluded: [...line.excluded, code], quantity: all ? String(line.pinned.length - 1) : line.quantity }]
  })
}
/** 换新：挑中的设备变了，“换下哪台”跟着移给同一行、同型号新挑的那台；移不过去的记下来让人重选。before：上一次挑的。 */
export function carryReplaces(lines: Line[], before: ReadonlyMap<string, Picked[]>, after: ReadonlyMap<string, Picked[]>): Line[] {
  const next = lines.map(line => {
    const now = after.get(line.key) ?? [], had = before.get(line.key) ?? [], held = new Set(now.flatMap(pick => pick.codes)), old = new Set(had.flatMap(pick => pick.codes))
    const pairs = Object.entries(line.replaces), lost = pairs.filter(([code]) => !held.has(code))
    // 数量正在改、还没写好时先不动
    if (!now.length || !lost.length) return line
    const replaces = Object.fromEntries(pairs.filter(([code]) => held.has(code))), unpaired = [...line.unpaired]
    for (const [code, down] of lost) {
      if (!down) continue
      const model = had.find(pick => pick.codes.includes(code))?.model_id
      const fresh = now.find(pick => pick.model_id === model)?.codes.find(item => !old.has(item) && !replaces[item])
      if (fresh) replaces[fresh] = down
      else unpaired.push(down)
    }
    return { ...line, replaces, unpaired }
  })
  return next.some((line, index) => line !== lines[index]) ? next : lines
}
export function shipmentLines(lines: Line[], picks: ReadonlyMap<string, Picked[]>, replacing: boolean): ShipmentLineInput[] {
  return lines.flatMap(line => (picks.get(line.key) ?? []).flatMap((pick): ShipmentLineInput[] => {
    const unit_price = line.target.type === 'BUNDLE' ? null : readMoney(line.unit_price) ?? null
    if (!pick.device) return isZero(pick.quantity) ? [] : [{ model_id: pick.model_id, quantity: pick.quantity, unit_price }]
    return pick.codes.map(device_code => ({ device_code, unit_price, ...(replacing && line.replaces[device_code] ? { replaces_code: line.replaces[device_code] } : {}) }))
  }))
}

/* —— 收货方 —— */
export type Candidate = { type: 'COMPANY' | 'CUSTOMER'; id: string; name: string }
const COMMON = /股份有限公司|有限责任公司|有限公司|农民专业合作社|专业合作社|合作社|公司|[()（）]/g
/** 名称像不像：去掉“有限公司”这类字后互相包含，或相同的两字组合过半。 */
function alike(a: string, b: string): boolean {
  const x = plain(a).replace(COMMON, ''), y = plain(b).replace(COMMON, '')
  if (x.length < 2 || y.length < 2) return plain(a) === plain(b)
  if (x.includes(y) || y.includes(x)) return true
  const pairs = (text: string) => new Set(Array.from({ length: text.length - 1 }, (_, i) => text.slice(i, i + 2)))
  const left = pairs(x), right = pairs(y)
  return [...left].filter(pair => right.has(pair)).length * 2 / (left.size + right.size) >= .5
}
const digits = (phone: string | null) => (phone ?? '').replace(/\D/g, '').replace(/^86(?=1\d{10}$)/, '')
/** 名称完全一致才自动选中；同名但电话不同的零售客户、名称相近的列出来让人选。 */
export function matchRecipient(name: string | null, phone: string | null, companies: Company[], customers: Customer[]): { chosen: Candidate | null; similar: Candidate[] } {
  const wanted = name?.trim()
  if (!wanted) return { chosen: null, similar: [] }
  const all: Candidate[] = [...companies.map(item => ({ type: 'COMPANY' as const, id: item.organization_id, name: item.name })), ...customers.map(item => ({ type: 'CUSTOMER' as const, id: item.customer_id, name: item.name }))]
  const same = all.filter(item => item.name.trim() === wanted), called = digits(phone)
  const other = (item: Candidate) => { const saved = item.type === 'CUSTOMER' ? digits(customers.find(row => row.customer_id === item.id)!.phone) : ''; return !!called && !!saved && called !== saved }
  return same.length === 1 && !other(same[0]) ? { chosen: same[0], similar: [] } : { chosen: null, similar: same.length ? same : all.filter(item => alike(item.name, wanted)).slice(0, 5) }
}

/* —— 分批 —— */
/** “再进一批 / 再出一批”：减去这份单据已经开过的数量，套装拆开算；全部开完的行不再列。 */
export function remaining(lines: Line[], used: BundleItem[], models: Model[]): Line[] {
  const left = new Map<string, string>()
  for (const item of used) left.set(item.model_id, quantityText(sumMoney([left.get(item.model_id) ?? '0', item.quantity])))
  if (!left.size) return lines
  return lines.flatMap(line => {
    if (line.target.type !== 'MODEL' && line.target.type !== 'BUNDLE') return [line]
    const wanted = needs(line, models)
    if (!wanted.length) return [line]
    const rest = wanted.map(need => {
      const done = left.get(need.model_id) ?? '0', quantity = subtract(need.quantity, done)
      left.set(need.model_id, subtract(done, need.quantity))
      return { model_id: need.model_id, quantity }
    })
    if (rest.every((item, index) => item.quantity === wanted[index].quantity)) return [line]
    // 数量已经不是单据上的数，不再拿单据的金额来对
    const source = line.source && { ...line.source, amount: null }
    return rest.filter(item => !isZero(item.quantity)).map((item, index) => ({ ...line, key: `${line.key}-${index}`, source, target: { type: 'MODEL' as const, model_id: item.model_id }, auto: { type: 'MODEL' as const, model_id: item.model_id }, quantity: item.quantity, unit_price: line.target.type === 'BUNDLE' ? '' : line.unit_price, serials: '', split: line.target.type === 'BUNDLE' }))
  })
}
