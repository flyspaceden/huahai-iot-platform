declare module 'qrcode' {
  export function toString(text: string, opts?: Record<string, unknown>, cb?: (error: Error | null | undefined, out?: string) => void): void
  const _default: { toString: typeof toString }
  export default _default
}
