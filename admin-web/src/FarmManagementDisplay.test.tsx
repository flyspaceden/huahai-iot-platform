import { render, screen } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import { openCompany } from './test/farmCompany'

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })
it.each([403, 500])('进入公司失败%s：显示原因，不显示生产管理，可以刷新重试', async status => {
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: { reason_code: status === 403 ? 'SCOPE_FORBIDDEN' : 'SERVICE_UNAVAILABLE', message: 'failure' } }), { status, headers: { 'Content-Type': 'application/json' } })))
  openCompany('company')
  render(<FarmWorkspace />)
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(screen.queryByRole('navigation', { name: '生产管理分区' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '刷新工作台' })).toBeEnabled()
})

