// 页面的公司由顶栏定：单独渲染页面的测试用地址栏 company_id 代替顶栏切换。
import { act } from '@testing-library/react'
import { switchCompany } from '../companySelection'

export function openCompany(id: string) {
  act(() => {
    const query = new URLSearchParams(window.location.search)
    if (id) query.set('company_id', id); else query.delete('company_id')
    window.history.replaceState(null, '', '/?' + query)
    window.dispatchEvent(new CustomEvent('huahai-farm-company-changed', { detail: id }))
  })
}
export const openedCompany = () => new URLSearchParams(window.location.search).get('company_id') ?? ''
/** 有没保存的内容时换公司会先问；这里一律答“取消”，返回是否问过。 */
export function companySwitchAsks() {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  try {
    if (switchCompany('another-company')) openCompany(openedCompany())
    return confirm.mock.calls.length > 0
  } finally { confirm.mockRestore() }
}
