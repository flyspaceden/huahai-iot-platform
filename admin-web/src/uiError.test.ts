import { uiError } from './uiError'

it('英文网络与服务错误给出中文下一步，保留原错误供原重试逻辑判断', () => {
  const error = Object.assign(new Error('Failed to fetch'), { reasonCode: 'NETWORK_UNAVAILABLE' })
  expect(uiError(error)).toBe('服务暂未连接，请检查网络后重试。')
  expect(error.message).toBe('Failed to fetch'); expect(error.reasonCode).toBe('NETWORK_UNAVAILABLE')
  expect(uiError(new Error('database transport unavailable'), '暂时无法读取探头，请重试。')).toBe('暂时无法读取探头，请重试。')
})
it('具体中文原因与数量单位原样保留，权限/版本代码不直接呈现为英文报错', () => {
  expect(uiError(new Error('溶氧低于3 mg/L，请核对。'))).toBe('溶氧低于3 mg/L，请核对。')
  expect(uiError({ reasonCode: 'SCOPE_FORBIDDEN', message: 'scope denied' })).toContain('权限')
  expect(uiError({ reason_code: 'VERSION_CONFLICT' })).toContain('版本已变化')
  expect(uiError(undefined)).toContain('稍后重试')
  expect(uiError(new Error('读取失败：Network Error，请稍后重试。'))).toBe('读取失败：网络连接失败，请稍后重试。')
})


it('中英文混合原生诊断使用中文兜底，型号、协议、指标与编号原样保留', () => {
  const original = new Error('读取失败：TypeError: Cannot read properties of undefined')
  expect(uiError(original, '暂时无法读取资料，请重新读取。')).toBe('暂时无法读取资料，请重新读取。')
  expect(original.message).toContain('TypeError')
  expect(uiError({ message: '参数失败：1 validation error for SensorConfig' }, '请核对参数后重试。')).toBe('请核对参数后重试。')
  const domain = '型号 X-1234 使用 Modbus RTU，pH/TDS 与 3 mg/L，编号 11111111-1111-4111-8111-111111111111 需核对。'
  expect(uiError(new Error(domain))).toBe(domain)
})

it('明确权限拒绝先转换中文，不暴露内部动作串且保留原诊断', () => {
  for (const reasonCode of ['FUNCTION_FORBIDDEN', 'FUNCTION_PERMISSION_FORBIDDEN', undefined]) {
    const error = Object.assign(new Error('没有此功能动作权限: iot.alert_rules.read'), { reasonCode })
    expect(uiError(error)).toBe('当前账号没有此项权限，请联系公司负责人。')
    expect(error.message).toBe('没有此功能动作权限: iot.alert_rules.read'); expect(error.reasonCode).toBe(reasonCode)
  }
  expect(uiError(new Error('型号 iot.alert_rules.read 需核对。'))).toBe('型号 iot.alert_rules.read 需核对。')
})
it('读取接入未配置给出用户下一步，不把适配器术语当作现场状态', () => {
  for (const error of [{ reasonCode: 'IOT_READ_UNAVAILABLE', message: '物联网读取适配尚未配置' }, new Error('知识读取适配尚未配置')]) {
    expect(uiError(error)).toBe('相关数据暂时无法读取，请联系公司负责人检查数据接入。')
    expect(error.message).toContain('读取适配尚未配置')
  }
})
