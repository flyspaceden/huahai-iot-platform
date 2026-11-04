import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmTemplateEditor from './FarmTemplateEditor'
import { FarmRequestError, type FarmClient } from './api/farm'
import { AdminRequestError } from './api/http'

const template = { template_id: 'template', name: '养殖记录', organization_id: 'company' }
const compute = { expression: 'm * 10', scope: 'RECORD', precision: 2, inputs: [{ name: 'm', source: 'EXTRA_VALUE', field_key: 'manual' }] }
const fields = [
  { key: 'manual', label: '人工，测量,数值', value_type: 'NUMBER', unit: '公斤', required: true, section: '现场记录', event_types: ['FEED'], retained: { important: true } },
  { key: 'reference', label: '参考量', value_type: 'NUMBER', unit: '公斤', required: false, section: '现场记录', event_types: ['FEED'], compute },
  { key: 'note', label: '备注', value_type: 'STRING', unit: null, required: false, section: null, event_types: ['OBSERVATION'] },
]
const current = { template_id: 'template', version: 3, fields, sections: ['现场记录', '保留空分组'], required_attachments: 2 }
const versions = { items: [{ template_id: 'template', version: 1, fields: [{ key: 'old', label: '历史字段', value_type: 'STRING' }], sections: ['旧分组'], required_attachments: 1 }, current], has_more: false }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const makeRequest = () => vi.fn().mockImplementation((_path: string, method = 'GET') => Promise.resolve(method === 'GET' ? structuredClone(versions) : { template_id: 'template', version: 4 }))
async function mount(request = makeRequest(), props: Partial<React.ComponentProps<typeof FarmTemplateEditor>> = {}) {
  const saved = vi.fn(), close = vi.fn(), pending = vi.fn()
  const result = render(<FarmTemplateEditor client={clientFor(request)} company="company" userId="actor" template={template} canRead canPublish onClose={close} onSaved={saved} onPendingChange={pending} {...props} />)
  if (props.canRead !== false) await screen.findByLabelText('字段1名称')
  return { request, saved, close, pending, ...result }
}
const save = () => fireEvent.click(screen.getByRole('button', { name: '保存模板新版本' }))
const writes = (request: ReturnType<typeof vi.fn>) => request.mock.calls.filter(call => call[1] === 'POST')

it('按字段行编辑，不拆逗号标签，保留公式、作业范围、未知属性、分组和附件要求，自动携带当前版本', async () => {
  const { request, saved, pending } = await mount()
  expect(screen.getByLabelText('字段1名称')).toHaveValue('人工，测量,数值')
  fireEvent.change(screen.getByLabelText('字段1名称'), { target: { value: '现场，人工,读数' } })
  expect(pending).toHaveBeenLastCalledWith(true)
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0]).toEqual(['/organizations/company/templates/template/versions', 'POST', {
    client_command_id: expect.any(String), expected_version: 3, required_attachments: 2, sections: ['现场记录', '保留空分组'], fields: [{ ...fields[0], label: '现场，人工,读数' }, fields[1], fields[2]],
  }])
  expect(screen.getByRole('button', { name: '保存模板新版本' })).toBeDisabled()
})

it('字段和分组独立排序，分组改名跟随稳定关联，空分组不会因没有字段丢失', async () => {
  const { request, saved } = await mount()
  fireEvent.click(screen.getByRole('button', { name: '上移字段3' }))
  fireEvent.change(screen.getByLabelText('分组1名称'), { target: { value: '巡塘，现场' } })
  fireEvent.click(screen.getByRole('button', { name: '上移分组2' }))
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2]).toMatchObject({ sections: ['保留空分组', '巡塘，现场'], fields: [{ key: 'manual', section: '巡塘，现场' }, { key: 'note', section: null }, { key: 'reference', section: '巡塘，现场', compute }] })
})

it('增加字段自动生成编号，普通填写不需要编号；高级设置仍能修改未关联公式的编号', async () => {
  const { request, saved } = await mount()
  fireEvent.click(screen.getByRole('button', { name: '增加字段' }))
  const generated = (screen.getByLabelText('字段4编号') as HTMLInputElement).value
  expect(generated).toMatch(/^field_[a-f\d]{32}$/)
  fireEvent.change(screen.getByLabelText('字段4名称'), { target: { value: '复测备注' } })
  fireEvent.change(screen.getByLabelText('字段4编号'), { target: { value: 'followup_note' } })
  fireEvent.change(screen.getByLabelText('字段4分组'), { target: { value: (screen.getByLabelText('字段1分组') as HTMLSelectElement).value } })
  fireEvent.click(screen.getByLabelText('字段4必填'))
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2].fields[3]).toMatchObject({ key: 'followup_note', label: '复测备注', value_type: 'STRING', section: '现场记录', required: true })
})

it('可以移除普通字段和空组，关联公式的字段及输入不允许被误删或改编号', async () => {
  const { request, saved } = await mount()
  expect(screen.getByRole('button', { name: '移除字段1' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '移除字段2' })).toBeDisabled()
  expect(screen.getByLabelText('字段1编号')).toBeDisabled()
  expect(screen.getByLabelText('字段2编号')).toBeDisabled()
  expect(screen.getByLabelText('字段2类型')).toBeDisabled()
  expect(screen.getByRole('button', { name: '移除分组1' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '移除字段3' }))
  fireEvent.click(screen.getByRole('button', { name: '移除分组2' }))
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2]).toMatchObject({ fields: fields.slice(0, 2), sections: ['现场记录'] })
})

it('修改公式关联单位需要公式配置权限，公式内容保持原样', async () => {
  const request = makeRequest(), { saved } = await mount(request, { canConfigureFormulas: true })
  expect(screen.getByLabelText('字段1单位')).not.toBeDisabled()
  fireEvent.change(screen.getByLabelText('字段2单位'), { target: { value: '克' } })
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2].fields[1]).toEqual({ ...fields[1], unit: '克' })
})

it('历史版本可查看但不能保存，当前版本选择回来后恢复完整字段', async () => {
  await mount()
  fireEvent.change(screen.getByLabelText('模板版本'), { target: { value: '1' } })
  expect(screen.getByLabelText('字段1名称')).toHaveValue('历史字段')
  expect(screen.getByLabelText('字段1名称')).toBeDisabled()
  expect(screen.queryByRole('button', { name: '保存模板新版本' })).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('模板版本'), { target: { value: '3' } })
  expect(screen.getByLabelText('字段1名称')).toHaveValue(fields[0].label)
  expect(screen.getByLabelText('字段1名称')).not.toBeDisabled()
})

it('未获查看权限不读取，平台模板和非本公司模板不允许发布', async () => {
  const request = makeRequest(), { rerender } = await mount(request, { canRead: false })
  expect(request).not.toHaveBeenCalled()
  rerender(<FarmTemplateEditor client={clientFor(request)} company="company" userId="actor" template={{ ...template, organization_id: null }} canRead canPublish onClose={vi.fn()} onSaved={vi.fn()} />)
  await screen.findByLabelText('字段1名称')
  expect(screen.getByLabelText('字段1名称')).toBeDisabled(); expect(screen.queryByRole('button', { name: '保存模板新版本' })).not.toBeInTheDocument()
  rerender(<FarmTemplateEditor client={clientFor(request)} company="company" userId="actor" template={{ ...template, organization_id: 'other' }} canRead canPublish onClose={vi.fn()} onSaved={vi.fn()} />)
  await waitFor(() => expect(screen.getByLabelText('字段1名称')).toBeDisabled())
})

it('未知结果锁住字段、版本和关闭，按原UUID原请求内容重试', async () => {
  const request = makeRequest()
  request.mockImplementation((_path: string, method = 'GET') => method === 'GET' ? Promise.resolve(structuredClone(versions)) : writes(request).length === 1 ? Promise.reject(new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断')) : Promise.resolve({ template_id: 'template', version: 4 }))
  const { saved, close } = await mount(request)
  fireEvent.change(screen.getByLabelText('字段3名称'), { target: { value: '已编辑的备注' } })
  save(); await screen.findByRole('button', { name: '用原操作重试保存' })
  expect(screen.getByLabelText('字段3名称')).toBeDisabled(); expect(screen.getByLabelText('模板版本')).toBeDisabled()
  expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
  fireEvent.keyDown(document, { key: 'Escape' }); expect(close).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试保存' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2]).toEqual(writes(request)[1][2])
})

it('保存响应缺少合法版本回执时保留命令，不宣称成功', async () => {
  const request = makeRequest().mockImplementation((_path: string, method = 'GET') => Promise.resolve(method === 'GET' ? structuredClone(versions) : { version: 4 }))
  const { saved } = await mount(request)
  save(); await screen.findByRole('button', { name: '用原操作重试保存' })
  expect(saved).not.toHaveBeenCalled(); expect(screen.getByRole('alert')).toHaveTextContent('回执尚未确认')
})

it('普通后台会话的网络错误也锁住原命令，不仅限本地FarmRequestError', async () => {
  const request = makeRequest().mockImplementation((_path: string, method = 'GET') => method === 'GET' ? Promise.resolve(structuredClone(versions)) : Promise.reject(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE')))
  await mount(request)
  save(); await screen.findByRole('button', { name: '用原操作重试保存' })
  expect(screen.getByLabelText('字段3名称')).toBeDisabled()
  expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
})

it('CAS冲突保留输入并禁保存，明确放弃编辑后才重新读取版本', async () => {
  const request = makeRequest().mockImplementation((_path: string, method = 'GET') => method === 'GET' ? Promise.resolve(structuredClone(versions)) : Promise.reject(new FarmRequestError('VERSION_CONFLICT', '版本冲突')))
  await mount(request)
  fireEvent.change(screen.getByLabelText('字段3名称'), { target: { value: '保留我的输入' } })
  save(); await screen.findByRole('alert')
  expect(screen.getByLabelText('字段3名称')).toHaveValue('保留我的输入'); expect(screen.getByRole('button', { name: '保存模板新版本' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '放弃编辑并读取最新版本' }))
  await waitFor(() => expect(screen.getByLabelText('字段3名称')).toHaveValue('备注'))
})

it('非法编号、重复编号或重复分组不发发布请求', async () => {
  const { request } = await mount()
  fireEvent.change(screen.getByLabelText('字段3编号'), { target: { value: 'manual' } })
  save(); expect(await screen.findByRole('alert')).toHaveTextContent('重复'); expect(writes(request)).toHaveLength(0)
  fireEvent.change(screen.getByLabelText('字段3编号'), { target: { value: '9bad' } })
  save(); expect(await screen.findByRole('alert')).toHaveTextContent('须以字母开头'); expect(writes(request)).toHaveLength(0)
  fireEvent.change(screen.getByLabelText('字段3编号'), { target: { value: 'note' } })
  fireEvent.change(screen.getByLabelText('分组2名称'), { target: { value: '现场记录' } })
  save(); expect(await screen.findByRole('alert')).toHaveTextContent('分组'); expect(writes(request)).toHaveLength(0)
})

it('读取完整分页后按最大版本发布，不以bootstrap版本或首屏版本覆盖', async () => {
  const request = vi.fn().mockImplementation((path: string, method = 'GET') => Promise.resolve(method === 'POST' ? { template_id: 'template', version: 4 } : path.includes('cursor=next') ? { items: [current], has_more: false } : { items: [versions.items[0]], has_more: true, next_cursor: 'next' }))
  const { saved } = await mount(request)
  expect(screen.getByLabelText('字段1名称')).toHaveValue(fields[0].label)
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce()); expect(writes(request)[0][2].expected_version).toBe(3)
})

it('未发布模板可以不填技术版本号直接保存首版', async () => {
  const request = vi.fn().mockImplementation((_path: string, method = 'GET') => Promise.resolve(method === 'GET' ? { items: [], has_more: false } : { template_id: 'template', version: 1 }))
  const { saved } = renderForEmpty(request)
  await screen.findByRole('button', { name: '增加字段' })
  fireEvent.click(screen.getByRole('button', { name: '增加字段' })); fireEvent.change(screen.getByLabelText('字段1名称'), { target: { value: '巡塘记录' } })
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce()); expect(writes(request)[0][2]).toMatchObject({ expected_version: 0, required_attachments: 0, sections: [] })
})
function renderForEmpty(request: ReturnType<typeof vi.fn>) {
  const saved = vi.fn()
  render(<FarmTemplateEditor client={clientFor(request)} company="company" userId="actor" template={template} canRead canPublish onClose={vi.fn()} onSaved={saved} />)
  return { saved }
}

it('切公司后不会将旧保存回执用于新公司，卸载也不触发旧保存回调', async () => {
  let finish!: (result: { template_id: string; version: number }) => void
  const request = makeRequest().mockImplementation((_path: string, method = 'GET') => method === 'GET' ? Promise.resolve(structuredClone(versions)) : new Promise(resolve => { finish = resolve })), client = clientFor(request), saved = vi.fn()
  const { rerender, unmount } = await mount(request, { client, onSaved: saved })
  save()
  rerender(<FarmTemplateEditor client={client} company="other" userId="actor" template={{ ...template, organization_id: 'other' }} canRead canPublish onClose={vi.fn()} onSaved={saved} />)
  await screen.findByLabelText('字段1名称')
  await act(async () => finish({ template_id: 'template', version: 4 })); expect(saved).not.toHaveBeenCalled()
  save(); unmount(); await act(async () => finish({ template_id: 'template', version: 4 })); expect(saved).not.toHaveBeenCalled()
})

it('字段解除分组显式保存为空值，空分组不会自动删除', async () => {
  const { request, saved } = await mount()
  fireEvent.change(screen.getByLabelText('字段1分组'), { target: { value: '' } })
  save(); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2].fields[0].section).toBeNull()
  expect(writes(request)[0][2].sections).toEqual(['现场记录', '保留空分组'])
})

it('未保存修改不能被关闭或Escape默默丢弃，明确放弃才关闭', async () => {
  const { close } = await mount()
  fireEvent.change(screen.getByLabelText('字段3名称'), { target: { value: '待保存备注' } })
  expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
  fireEvent.keyDown(document, { key: 'Escape' }); expect(close).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '放弃修改并关闭' })); expect(close).toHaveBeenCalledOnce()
})

it.each([new SyntaxError('无法解析回执'), new Error('无错误码'), new FarmRequestError('SERVICE_UNAVAILABLE', '服务暂不可用', 503), new FarmRequestError('TIMEOUT', '请求超时', 408), new FarmRequestError('RATE_LIMITED', '请求受限', 429), new FarmRequestError('HTTP_200', '成功响应缺少数据')])('请求发出后的未知异常保留原命令重试：%s', async failure => {
  const request = makeRequest().mockImplementation((_path: string, method = 'GET') => method === 'GET' ? Promise.resolve(structuredClone(versions)) : writes(request).length === 1 ? Promise.reject(failure) : Promise.resolve({ template_id: 'template', version: 4 }))
  const { saved } = await mount(request)
  fireEvent.change(screen.getByLabelText('字段3名称'), { target: { value: '原命令内容' } })
  save(); await screen.findByRole('button', { name: '用原操作重试保存' })
  expect(screen.getByRole('button', { name: '放弃修改并关闭' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试保存' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2]).toEqual(writes(request)[1][2])
})

it('字段本地校验未通过时没有已发送命令，不进入未知结果锁定', async () => {
  const { request } = await mount()
  fireEvent.change(screen.getByLabelText('字段3编号'), { target: { value: 'bad key' } })
  save(); await screen.findByRole('alert')
  expect(writes(request)).toHaveLength(0); expect(screen.queryByRole('button', { name: '用原操作重试保存' })).not.toBeInTheDocument()
  expect(screen.getByLabelText('字段3编号')).toBeEnabled(); expect(screen.getByRole('button', { name: '放弃修改并关闭' })).toBeEnabled()
})

it('权限prop变化保留未保存内容，字段只读且不重新加载版本', async () => {
  const request = makeRequest(), client = clientFor(request), close = vi.fn(), saved = vi.fn()
  const { rerender } = await mount(request, { client, onClose: close, onSaved: saved })
  fireEvent.change(screen.getByLabelText('字段3名称'), { target: { value: '权限变化也要保留' } })
  rerender(<FarmTemplateEditor client={client} company="company" userId="actor" template={template} canRead={false} canPublish={false} canConfigureFormulas={false} onClose={close} onSaved={saved} />)
  expect(screen.getByLabelText('字段3名称')).toHaveValue('权限变化也要保留'); expect(screen.getByLabelText('字段3名称')).toBeDisabled()
  expect(request).toHaveBeenCalledTimes(1); expect(screen.getByRole('button', { name: '放弃修改并关闭' })).toBeEnabled()
})

it('未知保存失权后原操作可见且保留，同公司同账号重新获权后原UUID核对', async () => {
  const request = makeRequest().mockImplementation((path: string, method = 'GET') => path.endsWith('/bootstrap') ? Promise.resolve({ organization: { organization_id: 'company' }, member: { user_id: 'actor', permissions: ['templates.read', 'templates.publish'] } }) : method === 'GET' ? Promise.resolve(structuredClone(versions)) : writes(request).length === 1 ? Promise.reject(new FarmRequestError('NETWORK_UNAVAILABLE', '断线')) : Promise.resolve({ template_id: 'template', version: 4 })), client = clientFor(request), saved = vi.fn()
  const { rerender } = await mount(request, { client, onSaved: saved })
  fireEvent.change(screen.getByLabelText('字段3名称'), { target: { value: '保留原操作' } })
  save(); await screen.findByRole('button', { name: '用原操作重试保存' })
  rerender(<FarmTemplateEditor client={client} company="company" userId="actor" template={template} canRead={false} canPublish={false} onClose={vi.fn()} onSaved={saved} />)
  expect(screen.getByLabelText('字段3名称')).toHaveValue('保留原操作'); expect(screen.getByRole('button', { name: '放弃修改并关闭' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重新读取模板权限' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试保存' }))
  await waitFor(() => expect(saved).toHaveBeenCalledOnce()); expect(writes(request)[0][2]).toEqual(writes(request)[1][2])
})

it('恢复权限时拒绝同公司另一账号，不以原UUID替另一人提交', async () => {
  const request = makeRequest().mockImplementation((path: string, method = 'GET') => path.endsWith('/bootstrap') ? Promise.resolve({ organization: { organization_id: 'company' }, member: { user_id: 'other-actor', permissions: ['templates.read', 'templates.publish'] } }) : method === 'GET' ? Promise.resolve(structuredClone(versions)) : Promise.reject(new FarmRequestError('AUTH_REQUIRED', '登录失效')))
  await mount(request)
  save(); await screen.findByRole('button', { name: '重新读取模板权限' }); fireEvent.click(screen.getByRole('button', { name: '重新读取模板权限' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('登录身份已变化'))
  expect(writes(request)).toHaveLength(1); expect(screen.queryByRole('button', { name: '保存模板新版本' })).not.toBeInTheDocument()
})

it('提交中改变权限后晚到成功不能清原命令，权限恢复再核对同一请求', async () => {
  let finish!: (result: { template_id: string; version: number }) => void
  const request = makeRequest().mockImplementation((_path: string, method = 'GET') => method === 'GET' ? Promise.resolve(structuredClone(versions)) : writes(request).length === 1 ? new Promise(resolve => { finish = resolve }) : Promise.resolve({ template_id: 'template', version: 4 })), client = clientFor(request), saved = vi.fn(), close = vi.fn()
  const { rerender } = await mount(request, { client, onSaved: saved, onClose: close })
  fireEvent.change(screen.getByLabelText('字段3名称'), { target: { value: '提交中的原内容' } }); save()
  rerender(<FarmTemplateEditor client={client} company="company" userId="actor" template={template} canRead canPublish={false} onClose={close} onSaved={saved} />)
  await act(async () => finish({ template_id: 'template', version: 4 })); expect(saved).not.toHaveBeenCalled()
  expect(screen.getByLabelText('字段3名称')).toHaveValue('提交中的原内容'); expect(screen.getByRole('button', { name: '放弃修改并关闭' })).toBeDisabled()
  rerender(<FarmTemplateEditor client={client} company="company" userId="actor" template={template} canRead canPublish onClose={close} onSaved={saved} />)
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试保存' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)[0][2]).toEqual(writes(request)[1][2])
})

it.each(['HTTP_401', 'ADMIN_HTTP_403'])('未知保存后%s仍保留原命令并提供原账号权限恢复入口', async code => {
  const request = makeRequest().mockImplementation((path: string, method = 'GET') => path.endsWith('/bootstrap') ? Promise.resolve({ organization: { organization_id: 'company' }, member: { user_id: 'actor', permissions: ['templates.read', 'templates.publish'] } }) : method === 'GET' ? Promise.resolve(structuredClone(versions)) : writes(request).length === 1 ? Promise.reject(new FarmRequestError('NETWORK_UNAVAILABLE', '断线')) : writes(request).length === 2 ? Promise.reject(new FarmRequestError(code, '访问被拒绝', code === 'HTTP_401' ? 401 : 403)) : Promise.resolve({ template_id: 'template', version: 4 }))
  const { saved } = await mount(request)
  save(); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试保存' })); await screen.findByRole('button', { name: '重新读取模板权限' })
  expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重新读取模板权限' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试保存' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(writes(request)).toHaveLength(3); expect(writes(request)[0][2]).toEqual(writes(request)[1][2]); expect(writes(request)[1][2]).toEqual(writes(request)[2][2])
})
