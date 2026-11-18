/** 只转换用户看到的错误文字，不改变原错误或供权限、重试使用的诊断代码。 */
export function uiError(reason: unknown, fallback = '操作暂未完成，请稍后重试。'): string {
  const value = reason && typeof reason === 'object' ? reason as Record<string, unknown> : null
  const message = reason instanceof Error ? reason.message : typeof value?.message === 'string' ? value.message : typeof reason === 'string' ? reason : ''
  const code = typeof value?.reasonCode === 'string' ? value.reasonCode : typeof value?.reason_code === 'string' ? value.reason_code : message
  if (['FUNCTION_FORBIDDEN', 'FUNCTION_PERMISSION_FORBIDDEN', 'PERMISSION_DENIED'].includes(code) || /^没有此功能动作权限\s*[:：]\s*[a-z][a-z0-9_.:-]*$/i.test(message.trim())) return '当前账号没有此项权限，请联系公司负责人。'
  if (code === 'IOT_READ_UNAVAILABLE' || /^(?:物联网|知识)?读取适配尚未配置$/.test(message.trim())) return '相关数据暂时无法读取，请联系公司负责人检查数据接入。'
  if (code === 'ORGANIZATION_ACTIVE_STATIONS_PRESENT') return '公司仍有启用中的基地，请先停用相关基地。'
  const translated = message.replace(/Network Error|Failed to fetch|Load failed|fetch failed/gi, '网络连接失败').replace(/Internal Server Error/gi, '服务暂不可用').replace(/Request failed with status code [0-9]+/gi, '请求未完成')
  if (/\b(?:TypeError|ReferenceError|SyntaxError|RangeError|EvalError|URIError|ValueError|ValidationError)\s*:|\bCannot read properties of (?:undefined|null)\b|\b[0-9]+ validation errors? for\b|\bInput should be\b/.test(message)) return fallback
  if (/[\u3400-\u9fff]/.test(message)) return translated
  if (/NETWORK|FAILED.?TO.?FETCH|LOAD FAILED|TIMEOUT|TIMED OUT|HTTP_5|RETRYABLE/i.test(code)) return '服务暂未连接，请检查网络后重试。'
  if (/AUTH|SESSION|UNAUTHORIZED|HTTP_401/i.test(code)) return '登录已失效，请重新登录后重试。'
  if (/FORBIDDEN|SCOPE|PERMISSION|HTTP_403/i.test(code)) return '当前账号没有此项权限，请联系公司负责人。'
  if (/VERSION_CONFLICT|STALE_VERSION|HTTP_409/i.test(code)) return '资料版本已变化，请重新读取后核对。'
  if (/NOT_FOUND|HTTP_404/i.test(code)) return '资料不存在或当前不可访问，请重新选择。'
  if (/VALIDATION|INVALID|RESPONSE_MALFORMED/i.test(code)) return '资料未通过校验，请核对填写内容后重试。'
  return fallback
}
