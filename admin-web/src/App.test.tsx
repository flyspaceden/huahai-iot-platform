import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from './App'

beforeEach(() => window.history.replaceState(null, '', '/'))

async function signIn(loginName = 'reviewer') {
  fireEvent.change(screen.getByLabelText('登录名'), { target: { value: loginName } })
  fireEvent.click(screen.getByRole('button', { name: '继续验证' }))
  const code = await screen.findByLabelText('6 位验证代码')
  fireEvent.change(code, { target: { value: '123456' } })
  fireEvent.click(screen.getByRole('button', { name: '验证并进入' }))
  await screen.findByRole('heading', { name: '运营总览' })
}

describe('管理后台演示', () => {
  it('保留真实养殖配置入口并在演示模式下阻止写入', async () => {
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: '补充配置草稿' }))
    expect(await screen.findByRole('heading', { name: '补充配置草稿' })).toBeInTheDocument()
    expect(screen.getByText('基地或管理接口不可用。')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '新增补充草稿' })).not.toBeInTheDocument()
  })

  it('完成 MFA 演示并始终标记测试数据', async () => {
    render(<App />)
    expect(screen.getByText('本演示仅使用隔离测试数据。')).toBeInTheDocument()
    await signIn()
    expect(screen.getAllByText(/测试生成数据/).length).toBeGreaterThan(0)
    expect(screen.getByRole('heading', { name: '武汉水产养殖基地' })).toBeInTheDocument()
    expect(document.querySelector('.fact-strip button:nth-child(3) strong')).toHaveTextContent('2')
    expect(screen.getByText('2 个申请待审核')).toBeVisible()
  })

  it('仅将已批准的计划准备为未下发草案', async () => {
    render(<App />)
    await signIn('controller')
    fireEvent.click(screen.getByRole('button', { name: '投喂计划' }))
    const prepare = (await screen.findAllByRole('button', { name: '准备命令草案' })).find((button) => !button.hasAttribute('disabled'))
    expect(prepare).toBeDefined()
    if (!prepare) throw new Error('missing enabled prepare action')
    fireEvent.click(prepare)
    expect(await screen.findByRole('dialog', { name: '准备投喂命令草案' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '确认准备草案' }))
    await waitFor(() => expect(screen.getByText(/已准备命令草案；未下发/)).toBeInTheDocument())
    expect(screen.getByText('未注册下发路由')).toBeInTheDocument()
  })

  it('审核角色不能准备投喂命令', async () => {
    render(<App />)
    await signIn('reviewer')
    fireEvent.click(screen.getByRole('button', { name: '投喂计划' }))
    const prepare = await screen.findAllByRole('button', { name: '准备命令草案' })
    expect(prepare.some((button) => !button.hasAttribute('disabled'))).toBe(false)
    expect(screen.getByText(/仅设备控制员可以准备命令草案/)).toBeInTheDocument()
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
    fireEvent.click(screen.getByRole('button', { name: '传感器' }))
    fireEvent.click(await screen.findByRole('tab', { name: '旧版档案' }))
    expect(await screen.findByText('41206 · mg/L')).toBeInTheDocument()
    expect(screen.getByText('41201 · °C')).toBeInTheDocument()
    expect(screen.getByText('41202 · —')).toBeInTheDocument()
  })

  it('可到达新增治理页面，并逐行保留 TEST_GENERATOR 来源标签', async () => {
    render(<App />)
    await signIn()
    for (const [button, heading] of [['用户、角色与会话', '用户、角色与会话'], ['生产批次', '生产批次'], ['检测档案', '检测档案与报告'], ['实时与历史遥测', '实时与历史遥测'], ['接入消息与拒绝', '接入消息与拒绝'], ['安全告警', '安全告警'], ['遥测更正申请', '遥测更正申请'], ['协议指标与变更', '协议指标与变更'], ['系统健康', '系统健康'], ['备份恢复与外部对接', '备份恢复与外部对接']] as const) {
      fireEvent.click(screen.getByRole('button', { name: button }))
      expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument()
      expect(screen.getAllByText(/测试生成数据|当前不适用/).length).toBeGreaterThan(0)
    }
  })

  it('遥测更正保留原值，并在证据抽屉明确禁止覆盖', async () => {
    render(<App />)
    await signIn()
    fireEvent.click(screen.getByRole('button', { name: '遥测更正申请' }))
    fireEvent.click(await screen.findByRole('button', { name: 'COR-TEST-004' }))
    expect(await screen.findByText('不可覆盖的原值')).toBeInTheDocument()
    expect(screen.getAllByText('7.2').length).toBeGreaterThanOrEqual(2)
    expect(screen.getAllByText('7.1').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText(/不会将建议值写回原值/)).toBeInTheDocument()
  })
})
