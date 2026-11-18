import { act, fireEvent, render, screen } from '@testing-library/react'
import { useLayoutEffect } from 'react'
import type { FarmClient } from './api/farm'
import { useQualityRead } from './qualityReportRead'

type Value = { title: string }
const valid = (value: Value) => typeof value?.title === 'string'
function Harness({ client, path = '/reports/A', preserve = true }: { client: FarmClient; path?: string; preserve?: boolean }) {
  const result = useQualityRead<Value>(client, path, valid, preserve)
  return <><button onClick={result.reload}>刷新</button>{result.loading && <p>正在更新</p>}{result.denied && <p>访问已结束</p>}{result.data && <details><summary>资料章节</summary><p>{result.data.title}</p></details>}</>
}
function clientWith(request: ReturnType<typeof vi.fn>) { return { request } as unknown as FarmClient }

it('同一份只读报告刷新时保留章节DOM与展开状态，成功后更新内容', async () => {
  let finish: (value: Value) => void = () => {}
  const request = vi.fn().mockResolvedValueOnce({ title: '原报告' }).mockImplementationOnce(() => new Promise<Value>(resolve => { finish = resolve }))
  render(<Harness client={clientWith(request)} />)
  await screen.findByText('原报告')
  fireEvent.click(screen.getByText('资料章节'))
  const section = screen.getByText('资料章节').closest('details')!
  expect(section.open).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  expect(screen.getByText('正在更新')).toBeVisible()
  expect(screen.getByText('原报告')).toBeVisible()
  expect(section.open).toBe(true)
  await act(async () => finish({ title: '更新报告' }))
  expect(await screen.findByText('更新报告')).toBeVisible()
  expect(screen.getByText('资料章节').closest('details')).toBe(section)
  expect(section.open).toBe(true)
})

it('切换报告路径时立即清除旧报告，不保留到新上下文', async () => {
  const request = vi.fn().mockResolvedValueOnce({ title: '原公司报告' }).mockImplementationOnce(() => new Promise(() => {}))
  const client = clientWith(request)
  const view = render(<Harness client={client} />)
  await screen.findByText('原公司报告')
  view.rerender(<Harness client={client} path="/reports/B" />)
  expect(screen.queryByText('原公司报告')).not.toBeInTheDocument()
})

it('认证客户端变化时清除原身份的同路径报告', async () => {
  const client = clientWith(vi.fn().mockResolvedValue({ title: '原身份报告' }))
  const view = render(<Harness client={client} />)
  await screen.findByText('原身份报告')
  view.rerender(<Harness client={clientWith(vi.fn().mockImplementation(() => new Promise(() => {})))} />)
  expect(screen.queryByText('原身份报告')).not.toBeInTheDocument()
})

it.each(['client', 'validator'])('更换%s时首个提交也不能带入旧报告', async kind => {
  const seen: Array<string | null> = []
  function Probe({ client, validate }: { client: FarmClient; validate: (value: Value) => boolean }) {
    const result = useQualityRead<Value>(client, '/reports/A', validate, true)
    useLayoutEffect(() => { seen.push(result.data?.title ?? null) })
    return <p>{result.data?.title}</p>
  }
  const client = clientWith(vi.fn().mockResolvedValueOnce({ title: '旧报告' }).mockImplementation(() => new Promise(() => {})))
  const view = render(<Probe client={client} validate={valid} />)
  await screen.findByText('旧报告')
  seen.length = 0
  view.rerender(<Probe client={kind === 'client' ? clientWith(vi.fn(() => new Promise(() => {}))) : client} validate={kind === 'validator' ? value => valid(value) : valid} />)
  expect(seen).not.toContain('旧报告')
})

it.each([401, 403, 404])('刷新收到%s时清除旧内容，不继续显示缓存报告', async status => {
  const request = vi.fn().mockResolvedValueOnce({ title: '旧报告内容' }).mockRejectedValueOnce({ status, reasonCode: 'FORBIDDEN' })
  render(<Harness client={clientWith(request)} />)
  await screen.findByText('旧报告内容')
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  await act(async () => {})
  expect(screen.queryByText('旧报告内容')).not.toBeInTheDocument()
  if (status !== 404) expect(screen.getByText('访问已结束')).toBeVisible()
})

it('未启用保留选项时，其他读取调用仍沿用原来的清空行为', async () => {
  const request = vi.fn().mockResolvedValueOnce({ title: '普通读取' }).mockImplementationOnce(() => new Promise(() => {}))
  render(<Harness client={clientWith(request)} preserve={false} />)
  await screen.findByText('普通读取')
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  expect(screen.queryByText('普通读取')).not.toBeInTheDocument()
})
