// 浏览器构建不引入 Node 全局类型，仅声明样式测试使用的标准库读取接口。
declare module 'node:fs' {
  export function readFileSync(path: string, encoding: 'utf8'): string
  export function readdirSync(path: string, options: { withFileTypes: true }): Array<{ name: string; isDirectory(): boolean }>
}
