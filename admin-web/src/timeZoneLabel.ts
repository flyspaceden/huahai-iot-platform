const zoneNames: Record<string, string> = { 'Asia/Shanghai': '北京时间', 'Asia/Hong_Kong': '香港时间', 'Asia/Taipei': '台北时间', 'America/New_York': '纽约时间', 'America/Los_Angeles': '洛杉矶时间', 'Europe/London': '伦敦时间', 'Australia/Sydney': '悉尼时间', UTC: '协调世界时', 'Etc/UTC': '协调世界时' }

/** 只转换界面名称；原时区标识、时间换算和归档依据由调用方保留。 */
export function timeZoneLabel(zone: unknown): string {
  if (typeof zone !== 'string' || !zone.trim()) return '时区未识别'
  if (Object.hasOwn(zoneNames, zone)) return zoneNames[zone]
  try {
    const name = new Intl.DateTimeFormat('zh-CN', { timeZone: zone, timeZoneName: 'longGeneric' }).formatToParts(new Date(0)).find(part => part.type === 'timeZoneName')?.value
    return name && /[\u3400-\u9fff]/.test(name) && !/[A-Za-z]/.test(name) ? name : '时区未识别'
  } catch { return '时区未识别' }
}
