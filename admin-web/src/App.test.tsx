import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'

// 分层侧栏里部分分组与三级（运维工具、高级）默认收起：要点组内页面先全部展开
const openTools = () => { for (const head of [...document.querySelectorAll<HTMLElement>('.admin-nav-group-head[aria-expanded="false"], .admin-nav-sub-head[aria-expanded="false"]')]) fireEvent.click(head) }


beforeEach(() => window.history.replaceState(null, '', '/'))

async function signIn(loginName = 'reviewer') {
  fireEvent.change(screen.getByLabelText('账号或手机号'), { target: { value: loginName } })
  fireEvent.click(screen.getByRole('button', { name: '登录并进入' }))
  await screen.findByRole('heading', { name: '运营总览' })
}

describe('管理后台演示', () => {
  it('演示登录（无验证器步骤）并始终标记测试数据', async () => {
    render(<App />)
    expect(screen.getByText('本演示仅使用隔离测试数据。')).toBeInTheDocument()
    await signIn()
    expect(screen.getAllByText(/测试生成数据/).length).toBeGreaterThan(0)
    expect(screen.getByRole('heading', { name: '武汉水产养殖基地' })).toBeInTheDocument()
    expect(document.querySelector('.ov-kpis button:nth-child(3) strong')).toHaveTextContent('2')
    expect(screen.getByText('2 个申请待审核')).toBeVisible()
  })

  it('证据抽屉支持键盘关闭并恢复焦点', async () => {
    render(<App />)
    await signIn()
    const trigger = screen.getByRole('button', { name: '查看基地证据' })
    trigger.focus()
    fireEvent.click(trigger)
    expect(await screen.findByRole('dialog', { name: '武汉水产养殖基地' })).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(trigger).toHaveFocus()
  })

  it('切换基地后只展示该基地范围并区分档案停用与联网状态', async () => {
    render(<App />)
    await signIn()
    // 基地下拉不在顶栏，而在页面顶部的范围条里；顶栏左侧是当前基地所属公司
    const banner = document.querySelector<HTMLElement>('.topbar')!
    expect(within(banner).queryByRole('combobox')).not.toBeInTheDocument()
    expect(within(banner).getByText('公司：华海农业')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: '基地与塘口范围' })).getByLabelText('当前基地')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('当前基地'), { target: { value: 'JZ-AQ-01' } })
    expect(await screen.findByRole('heading', { name: '荆州水产试验站' })).toBeInTheDocument()
    expect(screen.getByText('等待观测接入')).toBeInTheDocument()
    expect(screen.queryByText('GW-WH-001 · 正常')).not.toBeInTheDocument()
    expect(document.querySelector('.status-band')).toHaveTextContent('已停用')
    expect(document.querySelector('.status-band')).toHaveTextContent('测试生成数据')
  })

  it('水体传感器使用 v2.1 的 412xx 指标编码', async () => {
    render(<App />)
    await signIn()
    openTools()
    openTools()
    fireEvent.click(screen.getByRole('button', { name: '传感器' }))
    fireEvent.click(await screen.findByRole('tab', { name: '旧版档案' }))
    expect(await screen.findByText('41206 · mg/L')).toBeInTheDocument()
    expect(screen.getByText('41201 · °C')).toBeInTheDocument()
    expect(screen.getByText('41202 · —')).toBeInTheDocument()
  })

  it('可到达新增治理页面，并逐行保留 TEST_GENERATOR 来源标签', async () => {
    render(<App />)
    await signIn()
    // 旧版账号管理（人员高级设置、后台登录账号）只给平台超级管理员：演示审核账号看不到
    openTools(); openTools()
    expect(screen.queryByRole('button', { name: '后台登录账号' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '人员高级设置' })).not.toBeInTheDocument()
    for (const [button, heading] of [['检测档案', '检测档案'], ['实时与历史遥测', '实时与历史遥测'], ['接入消息与拒绝', '接入消息与拒绝'], ['系统安全事件', '系统安全事件'], ['遥测更正申请', '遥测更正申请'], ['协议指标与变更', '协议指标与变更'], ['系统健康', '系统健康'], ['备份恢复与外部对接', '备份恢复与外部对接']] as const) {
      if (!screen.queryByRole('button', { name: button })) openTools()
      fireEvent.click(screen.getByRole('button', { name: button }))
      expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument()
      expect(screen.getAllByText(/测试生成数据|当前不适用/).length).toBeGreaterThan(0)
    }
  })

  it('页面标题与侧栏名称一致', async () => {
    render(<App />)
    await signIn()
    for (const name of ['MQTT 接入', '传感器采集配置', '接入新传感器', '检测档案', '更多农事功能', '待审批', '建议审核', '采集程序升级', '新增网关接入'] as const) {
      // 技术页收在默认折叠的“运维工具”里
      if (!screen.queryByRole('button', { name })) openTools()
      fireEvent.click(screen.getByRole('button', { name }))
      expect(await screen.findByRole('heading', { level: 1, name })).toBeInTheDocument()
    }
  })

  it('遥测更正保留原值，并在证据抽屉明确禁止覆盖', async () => {
    render(<App />)
    await signIn()
    openTools(); fireEvent.click(screen.getByRole('button', { name: '遥测更正申请' }))
    fireEvent.click(await screen.findByRole('button', { name: 'COR-TEST-004' }))
    expect(await screen.findByText('不可覆盖的原值')).toBeInTheDocument()
    expect(screen.getAllByText('7.2').length).toBeGreaterThanOrEqual(2)
    expect(screen.getAllByText('7.1').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText(/不会将建议值写回原值/)).toBeInTheDocument()
  })
})
