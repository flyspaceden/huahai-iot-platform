// 上传前把照片压小：转成 JPEG，长边最多 2600，约 1–2 MB。PDF 原样上传。
const LONG_EDGE = 2600, TARGET = 2 * 1024 * 1024
export const MAX_BYTES = 8 * 1024 * 1024, MAX_FILES = 10
export type Upload = { content_type: string; bytes: Blob }

export const isPdf = (file: File) => file.type === 'application/pdf' || /\.pdf$/i.test(file.name)

export async function prepare(file: File): Promise<Upload> {
  if (isPdf(file)) {
    if (file.size > MAX_BYTES) throw new Error('这个 PDF 超过 8 MB')
    return { content_type: 'application/pdf', bytes: file }
  }
  let image: ImageBitmap
  // 手机竖着拍的照片按拍的方向摆正
  try { image = await createImageBitmap(file, { imageOrientation: 'from-image' }) } catch { throw new Error('这张照片打不开，请换成 JPG 或 PNG') }
  const scale = Math.min(1, LONG_EDGE / Math.max(image.width, image.height)), canvas = document.createElement('canvas')
  canvas.width = Math.round(image.width * scale)
  canvas.height = Math.round(image.height * scale)
  const pen = canvas.getContext('2d')
  if (!pen) throw new Error('这张照片打不开，请换成 JPG 或 PNG')
  // 透明的地方垫白，不然转成 JPEG 是黑的
  pen.fillStyle = '#fff'
  pen.fillRect(0, 0, canvas.width, canvas.height)
  pen.drawImage(image, 0, 0, canvas.width, canvas.height)
  image.close()
  let bytes: Blob | null = null
  for (const quality of [.86, .75, .6]) {
    bytes = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/jpeg', quality))
    if (bytes && bytes.size <= TARGET) break
  }
  if (!bytes || bytes.size > MAX_BYTES) throw new Error('这张照片打不开，请换成 JPG 或 PNG')
  return { content_type: 'image/jpeg', bytes }
}

export const toBase64 = (bytes: Blob) => new Promise<string>((resolve, reject) => {
  const reader = new FileReader()
  reader.onload = () => resolve(String(reader.result).replace(/^[^,]*,/, ''))
  reader.onerror = () => reject(new Error('文件读不出来，请重新选'))
  reader.readAsDataURL(bytes)
})
