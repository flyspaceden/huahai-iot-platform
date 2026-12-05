// AI 识别照片：私有照片走 FarmClient.mediaUrl 取临时地址；单张失败只影响那一张。
// 照片变化或卸载时中止未完成的请求，并释放所有已取到的 blob 地址。
import { useEffect, useState } from 'react'
import { releaseFarmMediaUrl, type FarmClient } from '../api/farm'
import { Dialog } from '../design'
import type { KbJobImage } from './kbRecognition.api'

type PhotoState = { status: 'loading' } | { status: 'ready'; url: string } | { status: 'error' }

export function KbPhotos({ client, company, images, title }: { client: FarmClient; company: string; images: KbJobImage[]; title: string }) {
  const [photos, setPhotos] = useState<Record<string, PhotoState>>({})
  const [open, setOpen] = useState<KbJobImage | null>(null)
  // 以公司 + 照片编号为准，父组件每次渲染给新数组也不会重取
  const key = company + '|' + images.map(i => i.asset_id).join(',')

  useEffect(() => {
    const abort = new AbortController()
    const owned: string[] = []
    setPhotos({})
    setOpen(null)
    for (const image of images) {
      client.mediaUrl(company, image.asset_id, 'VIEW', abort.signal).then(url => {
        if (abort.signal.aborted) { releaseFarmMediaUrl(url); return }
        owned.push(url)
        setPhotos(prev => ({ ...prev, [image.asset_id]: { status: 'ready', url } }))
      }, () => {
        if (!abort.signal.aborted) setPhotos(prev => ({ ...prev, [image.asset_id]: { status: 'error' } }))
      })
    }
    return () => { abort.abort(); owned.forEach(url => releaseFarmMediaUrl(url)) }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- key 已包含公司和照片编号
  }, [client, key])

  const openPhoto = open ? photos[open.asset_id] : undefined
  const openUrl = openPhoto?.status === 'ready' ? openPhoto.url : ''
  const label = (image: KbJobImage) => `${title} ${image.index}`

  return <div className="kb-photos">
    {images.map(image => {
      const photo = photos[image.asset_id] ?? { status: 'loading' }
      if (photo.status === 'error') return <span key={image.asset_id} className="kb-photo-thumb kb-photo-thumb--error">照片暂时无法查看</span>
      return <button key={image.asset_id} type="button" className="kb-photo-thumb" aria-label={`查看第 ${image.index} 张大图`} disabled={photo.status !== 'ready'} onClick={() => setOpen(image)}>
        {photo.status === 'ready' ? <img src={photo.url} alt={label(image)} /> : <span>读取中…</span>}
      </button>
    })}
    <Dialog open={Boolean(open && openUrl)} onClose={() => setOpen(null)} title={open ? label(open) : title} size="md">
      {open && openUrl && <div className="kb-photo-full">
        <img src={openUrl} alt={label(open)} />
        <a className="secondary" href={openUrl} target="_blank" rel="noreferrer">在新窗口打开原图</a>
      </div>}
    </Dialog>
  </div>
}
