import { render, screen } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

afterEach(() => vi.unstubAllGlobals())
it.each([403, 500])('公司目录失败%s保留失败，只有身份拒绝给出身份核对指引', async status => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: { reason_code: status === 403 ? 'SCOPE_FORBIDDEN' : 'SERVICE_UNAVAILABLE', message: 'failure' } }), { status, headers: { 'Content-Type': 'application/json' } })))
  render(<FarmWorkspace />)
  const alert = await screen.findByRole('alert')
  if (status === 403) expect(alert).toHaveTextContent('当前身份暂不能读取公司目录，请联系公司负责人或平台管理员核对。')
  else expect(alert).not.toHaveTextContent('公司负责人或平台管理员')
  expect(screen.getByLabelText('当前公司')).toBeDisabled()
  expect(screen.queryByRole('navigation', { name: '生产管理分区' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新工作台' })).toBeEnabled()
})

