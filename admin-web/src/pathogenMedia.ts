// 病原图片随网页一起打包（不跨域加载），按文件名查打包后的地址。
// 注意：线上 CSP 为 img-src 'self' data:；小于 4KB 的缩略图会被 Vite 内联成 data: URI，收紧 CSP 去掉 data: 前须先关掉 webp 内联。
// 不写死文件名：目录里删掉的图片自然查不到，界面按“图片待补”处理。
const modules = import.meta.glob('../../src/huahai_iot_admin/data/pathogen_media/*.webp', {eager: true, query: '?url', import: 'default'}) as Record<string, string>
const table: Record<string, string> = {}
for (const [path, url] of Object.entries(modules)) table[path.slice(path.lastIndexOf('/') + 1)] = url
export function mediaUrl(file: string): string | undefined {
  return Object.prototype.hasOwnProperty.call(table, file) ? table[file] : undefined
}
