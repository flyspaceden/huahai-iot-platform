const numbers = (version: string) => (version.match(/\d+/g) ?? []).slice(0, 3).map(Number)
/** 只提示升到更新的：现场试用的版本可能比安装包新。 */
export function newer(latest: string, active: string | null): boolean {
  if (!active) return false
  const [a, b] = [numbers(latest), numbers(active)]
  const at = [0, 1, 2].find(index => (a[index] ?? 0) !== (b[index] ?? 0))
  return at !== undefined && (a[at] ?? 0) > (b[at] ?? 0)
}
