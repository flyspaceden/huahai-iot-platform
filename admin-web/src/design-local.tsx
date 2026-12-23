import { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import {
  Button, Card, Checkbox, Dialog, Drawer, EmptyState, ErrorState, IconButton, KPI, KPIGrid, ListFrame, Loading, NumberField, PageHeader, Pill, Segmented, Select, Switch, Table, Tabs, TextField, Textarea, ToastProvider, Toolbar, compareValues, timeValue, useListView, useServerList, useToast,
  type TableColumn, type TableState, type Tone,
} from './design'

// 仅本机开发样张（vite dev 打开 /design-local.html，不进入生产构建）：
// 每个基础组件都用超长中文样例渲染，供人工检查和 scripts/dev/layout_audit.js 版面审计。

const LONG_POND = '示例基地东区三号高位养殖塘（南美白对虾标粗池，2026 年春季第二批）'
const LONG_METRIC = '溶解氧（底层探头，含温度补偿与盐度校正后的折算值）'

interface AlertRow { id: string; pond: string; metric: string; value: number; unit: string; level: Tone; levelText: string; since: string; owner: string }
const alertRows: AlertRow[] = [
  { id: 'a1', pond: LONG_POND, metric: LONG_METRIC, value: 2.8, unit: 'mg/L', level: 'crit', levelText: '严重', since: '12 分钟', owner: '示例成员甲（夜班值守负责人）' },
  { id: 'a2', pond: '2 号塘', metric: 'pH', value: 9.24, unit: '', level: 'warn', levelText: '预警', since: '1 小时 05 分', owner: '示例成员乙' },
  { id: 'a3', pond: '育苗车间 A-07 循环水池', metric: '水温', value: 31.6, unit: '℃', level: 'ok', levelText: '已恢复', since: '3 小时', owner: '—' },
]

const columns: TableColumn<AlertRow>[] = [
  { key: 'pond', title: '塘（基地 / 塘名 / 批次）', minWidth: 220, truncate: true },
  { key: 'metric', title: '指标名称与探头说明', minWidth: 180, truncate: true },
  { key: 'value', title: '当前读数', width: 110, align: 'right', render: row => `${row.value}${row.unit ? ` ${row.unit}` : ''}` },
  { key: 'level', title: '级别', width: 96, render: row => <Pill tone={row.level}>{row.levelText}</Pill> },
  { key: 'since', title: '持续时长', width: 116, align: 'right' },
  { key: 'owner', title: '处理人', minWidth: 140, truncate: true },
  { key: 'op', title: '操作', width: 112, render: () => <Button size="sm" variant="text">我来处理</Button> },
]

// 长列表样张：236 条，看筛选、排序、翻页和窄屏
interface DeviceRow { id: string; name: string; base: string; state: Tone; stateText: string; battery: number; seen: string }
const STATES: Array<[Tone, string]> = [['crit', '离线'], ['warn', '没装完'], ['ok', '正常']]
const deviceRows: DeviceRow[] = Array.from({ length: 236 }, (_, index) => {
  const [state, stateText] = STATES[index % 11 === 0 ? 0 : index % 7 === 0 ? 1 : 2]
  return { id: `d${index}`, name: `${index + 1} 号塘监测盒`, base: ['示例基地东区', '示例基地西区', LONG_POND][index % 3], state, stateText, battery: (index * 37) % 100, seen: new Date(Date.now() - index * 5_400_000).toISOString() }
})
const deviceColumns: TableColumn<DeviceRow>[] = [
  { key: 'name', title: '设备', minWidth: 180, truncate: true },
  { key: 'base', title: '基地', minWidth: 180, truncate: true },
  { key: 'state', title: '状态', width: 110, render: row => <Pill tone={row.state}>{row.stateText}</Pill> },
  { key: 'battery', title: '电量 %', width: 110, align: 'right' },
  { key: 'seen', title: '最近联系', width: 170, render: row => new Date(row.seen).toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) },
]
const deviceStates = STATES.map(([value, label]) => ({ value, label }))

function LocalList() {
  const list = useListView(deviceRows, {
    id: 'sample.devices', text: row => [row.name, row.base],
    filters: { state: { all: '全部', label: '状态', kind: 'chips', of: row => row.state, options: deviceStates }, base: { all: '全部基地', of: row => row.base }, seen: { all: '全部时间', kind: 'time', of: row => row.seen } },
    sorts: { name: { label: '名称', of: row => row.name }, battery: { label: '电量', of: row => row.battery }, seen: { label: '最近联系', of: row => timeValue(row.seen), first: 'desc' } },
  })
  return <ListFrame list={list} label="设备" unit="台" search="设备名、基地" end={<Button variant="primary">加设备</Button>}><Table label="设备" columns={deviceColumns} rows={list.rows} rowKey="id" list={list} onRowClick={() => undefined} /></ListFrame>
}

function RemoteList() {
  const list = useServerList({
    id: 'sample.remote', filters: { state: { all: '全部状态', options: deviceStates } }, sorts: { battery: { label: '电量' }, seen: { label: '最近联系', first: 'desc' } }, sort: { key: 'seen', dir: 'desc' }, size: 10,
    load: async ({ q, filters, sort, offset, limit }) => {
      await new Promise(done => window.setTimeout(done, 700))
      if (q === '断网') throw new Error('网络中断，请稍后重试')
      const found = deviceRows.filter(row => row.name.includes(q) && (!filters.state || row.state === filters.state))
      if (sort) found.sort((a, b) => compareValues(a[sort.key as 'battery'], b[sort.key as 'battery'], sort.dir))
      return { items: found.slice(offset, offset + limit), total: found.length }
    },
  })
  return (
    <ListFrame list={list} label="记录" search="设备名（输入“断网”看出错）" sortable>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 240px), 1fr))', gap: 'var(--sp-12)' }}>
        {list.rows.map(row => <Card key={row.id} title={row.name} description={row.base} actions={<Pill tone={row.state}>{row.stateText}</Pill>}>{`电量 ${row.battery}%`}</Card>)}
      </div>
    </ListFrame>
  )
}

function Showcase() {
  const toast = useToast()
  const [tab, setTab] = useState('open')
  const [range, setRange] = useState('24h')
  const [tableState, setTableState] = useState<TableState>('ready')
  const [drawer, setDrawer] = useState(false)
  const [dialog, setDialog] = useState(false)
  const [enabled, setEnabled] = useState(true)
  const [saving, setSaving] = useState(false)
  return (
    <main className="design-local" style={{ maxWidth: 1440, margin: '0 auto', padding: 'var(--sp-24) var(--sp-16)', display: 'grid', gap: 'var(--sp-24)' }}>
      <PageHeader
        eyebrow="预警 · 提醒设置（样张，所有文字都故意写得很长）"
        title={`${LONG_POND}的提醒设置与通知接收人`}
        description="这段说明故意写得很长，用来检查正文在窄屏下能否正常换行而不撑破页面：预警线比严重线更宽，读数持续越线达到设定分钟数才会提醒，恢复也需要持续达标。"
        actions={<>
          <Button onClick={() => setDialog(true)}>恢复默认值（全部指标）</Button>
          <Button variant="primary" loading={saving} onClick={() => { setSaving(true); window.setTimeout(() => { setSaving(false); toast.show({ message: '已保存提醒设置', tone: 'ok' }) }, 1200) }}>保存提醒设置</Button>
        </>}
      />

      <KPIGrid>
        <KPI label="进行中的严重预警（所有基地合计）" value={12} unit="条" tone="crit" size="lg" hint="比昨天同期多 4 条" />
        <KPI label="预警" value={37} unit="条" tone="warn" />
        <KPI label="今日已恢复" value={128} tone="ok" />
        <KPI label="平均处理用时" value="1,234,567.89" unit="分钟" />
      </KPIGrid>

      <Tabs label="预警分类" value={tab} onChange={setTab} items={[
        { key: 'open', label: '进行中', count: 49 }, { key: 'claimed', label: '已有人处理（等待恢复）', count: 7 },
        { key: 'muted', label: '已静默', disabled: true }, { key: 'closed', label: '已恢复 / 已关闭（近 30 天）', count: 1203 },
      ]} />

      <Toolbar label="筛选条件" end={<>
        <Segmented label="时间范围" value={range} onChange={setRange} options={[{ value: '24h', label: '24 小时' }, { value: '7d', label: '7 天' }, { value: '30d', label: '近 30 天（含已归档）' }]} />
        <IconButton label="刷新列表" icon="↻" variant="secondary" />
      </>}>
        <TextField label="搜索塘名称、基地名称或负责人姓名" placeholder="输入关键字，例如：三号塘、示例基地、示例" />
        <Select label="基地" placeholder="全部基地" options={[{ value: 'yx', label: '示例基地（海南文昌市会文镇冯家湾养殖示范区）' }, { value: 'dz', label: '东寨港基地' }]} />
        <Select label="指标" options={[{ value: 'do', label: LONG_METRIC }, { value: 'ph', label: 'pH' }]} />
      </Toolbar>

      <Segmented label="表格状态（样张切换）" value={tableState} onChange={value => setTableState(value as TableState)} options={[{ value: 'ready', label: '有数据' }, { value: 'loading', label: '加载中' }, { value: 'empty', label: '空' }, { value: 'error', label: '出错' }]} />
      <Table caption="预警列表" columns={columns} rows={alertRows} rowKey="id" state={tableState} rowTone={row => row.level} onRowClick={() => setDrawer(true)} onRetry={() => setTableState('ready')} emptyText="当前筛选条件下没有预警" maxHeight={360} />

      <PageHeader title="长列表" description="上面一份数据全在网页里，下面一份每次只向接口要一页（故意慢 0.7 秒）。" />
      <LocalList />
      <RemoteList />

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 320px), 1fr))', gap: 'var(--sp-16)' }}>
        <Card title={`${LONG_POND} · 溶氧提醒`} description="预警线和严重线可以分别设置；留空表示不检查该方向。" tone="crit" actions={<><Pill tone="crit">严重 · 持续 12 分钟</Pill><Button size="sm">查看曲线</Button></>}>
          <div style={{ display: 'grid', gap: 'var(--sp-12)' }}>
            <Switch label={`开启「${LONG_METRIC}」提醒`} checked={enabled} onChange={setEnabled} hint="关闭后不再评价此指标，已有预警会被关闭并留下记录。" />
            <NumberField label="预警下限（低于此值开始提醒）" unit="mg/L" defaultValue="4" layout="inline" />
            <NumberField label="严重下限" unit="mg/L" defaultValue="3" layout="inline" error="严重线必须比预警线更低" />
            <NumberField label="持续多久才提醒" unit="分钟" defaultValue="5" layout="inline" hint="1–240 分钟" />
          </div>
        </Card>
        <Card title="通知接收人" description="默认是塘负责人；可另外指定。">
          <div style={{ display: 'grid', gap: 'var(--sp-8)' }}>
            <Checkbox label="示例成员甲（夜班值守负责人，服务号已绑定，短信可用）" defaultChecked />
            <Checkbox label="示例成员乙" hint="没有可用通知方式：未关注服务号、未绑定手机号" />
            <Textarea label="备注" placeholder="例如：夜间优先电话联系" defaultValue={'超长不换行英文与编号测试：GW-20261118-0001-ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789-ABCDEFGHIJKLMNOPQRSTUVWXYZ'} />
          </div>
        </Card>
        <Card title="状态标签" description="五种色调，均带圆点；文字过长省略。">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--sp-8)' }}>
            <Pill tone="crit">严重</Pill><Pill tone="warn">预警</Pill><Pill tone="ok">已恢复</Pill><Pill tone="info">处理中</Pill><Pill tone="neutral">已静默</Pill>
            <Pill tone="warn">{`探头无数据（${LONG_POND}）`}</Pill>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--sp-8)', marginTop: 'var(--sp-12)' }}>
            <Button variant="primary">主要操作</Button><Button>次要操作</Button><Button variant="text">文字按钮</Button><Button variant="danger">删除提醒项</Button>
            <Button size="sm" loading>处理中</Button><Button disabled>不可用</Button>
            <Button>{`一个故意写得非常非常长的按钮文字，用于检查省略号与悬停全文是否正常（${LONG_POND}）`}</Button>
          </div>
        </Card>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 280px), 1fr))', gap: 'var(--sp-16)' }}>
        <Card flush><EmptyState title="还没有提醒项" description="先为这个塘开启至少一个指标的提醒，读数越线时才会通知接收人。" action={<Button variant="primary">开启默认提醒</Button>} /></Card>
        <Card flush><Loading label="正在读取最近 24 小时读数…" /></Card>
        <Card flush><ErrorState message="网络中断，当前仍显示上一次的数据。" onRetry={() => toast.show({ message: '正在重试', tone: 'info' })} /></Card>
      </div>

      <Drawer open={drawer} onClose={() => setDrawer(false)} title={`${LONG_POND} · 溶氧严重偏低`} description="2.8 mg/L，低于严重线 3.0，已持续 12 分钟" footer={<><Button onClick={() => setDrawer(false)}>稍后处理</Button><Button variant="primary" onClick={() => { setDrawer(false); toast.show({ message: '已由你认领处理', tone: 'ok' }) }}>我来处理</Button></>}>
        <Textarea label="处理记录" placeholder="写下已采取的措施，例如：已开增氧机 2 台" />
      </Drawer>
      <Dialog open={dialog} role="alertdialog" onClose={() => setDialog(false)} title="恢复默认值？" description="该塘所有指标的预警线、严重线和持续时间都会改回公司默认值。" footer={<><Button onClick={() => setDialog(false)}>取消</Button><Button variant="danger" onClick={() => { setDialog(false); toast.show({ message: `恢复失败：${LONG_POND} 的设置已被他人修改，请刷新后重试。`, tone: 'crit' }) }}>恢复默认值</Button></>} />
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <div className="admin-app" style={{ minHeight: '100vh', background: 'var(--bg)', color: 'var(--ink)' }}>
      <ToastProvider><Showcase /></ToastProvider>
    </div>
  </StrictMode>,
)
