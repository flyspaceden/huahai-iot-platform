// 项目不装 @types/node；这里只声明假盒子用到的几个。
declare module 'node:buffer' {
  export const Buffer: { from(data: string | Uint8Array | ArrayBuffer, encoding?: 'hex' | 'base64'): Uint8Array<ArrayBuffer> & { toString(encoding?: 'hex' | 'base64'): string } }
}
declare module 'node:child_process' {
  type Stream = { on(event: 'data', listener: (chunk: unknown) => void): void }
  export function spawn(command: string, args: string[], options: { cwd: string }): { stdout: Stream; stderr: Stream; stdin: { write(data: string): void; end(): void }; kill(): void }
  export function execFileSync(command: string, args: string[], options: { input: string }): { toString(): string }
}
declare module 'node:fs/promises' {
  export function mkdtemp(prefix: string): Promise<string>
  export function rm(path: string, options: { recursive: boolean; force: boolean }): Promise<void>
  export function writeFile(path: string, data: string): Promise<void>
}
declare module 'node:os' { export function tmpdir(): string }
declare module 'node:path' { export function join(...parts: string[]): string }
declare module 'node:process' { export function cwd(): string }
