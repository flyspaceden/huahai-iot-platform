import { useCallback, useEffect, useState } from 'react'
import { farmError, type FarmClient } from './api/farm'

export function useQualityRead<T>(client: FarmClient, path: string | null, validate: (value: T) => boolean) {
  const [revision, setRevision] = useState(0)
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string; loading: boolean; denied: boolean }>({ path, data: null, error: '', loading: Boolean(path), denied: false })
  useEffect(() => {
    const controller = new AbortController(); setState({ path, data: null, error: '', loading: Boolean(path), denied: false })
    if (path) void client.request<T>(path, 'GET', undefined, controller.signal).then(data => {
      if (controller.signal.aborted) return
      if (!validate(data)) throw new Error('资料未完整读取，请重新读取。')
      setState({ path, data, error: '', loading: false, denied: false })
    }).catch(reason => { if (!controller.signal.aborted) setState({ path, data: null, error: farmError(reason), loading: false, denied: Boolean(reason && typeof reason === 'object' && 'status' in reason && [401, 403].includes(Number(reason.status))) }) })
    return () => controller.abort()
  }, [client, path, revision, validate])
  const reload = useCallback(() => setRevision(value => value + 1), [])
  return { ...(state.path === path ? state : { path, data: null, error: '', loading: Boolean(path), denied: false }), reload }
}
export function QualityReadStatus({ loading, error, reload }: { loading: boolean; error: string; reload: () => void }) {
  return <>{loading && <p role="status">正在读取…</p>}{error && <div role="alert" className="quality-warning">{error}<div className="quality-actions"><button type="button" className="secondary" onClick={reload}>重新读取</button></div></div>}</>
}
