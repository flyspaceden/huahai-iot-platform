import { useCallback, useEffect, useRef, useState } from 'react'
import { farmError, type FarmClient } from './api/farm'
import { Button } from './design'

export function useQualityRead<T>(client: FarmClient, path: string | null, validate: (value: T) => boolean, preserveDataOnReload = false) {
  const [revision, setRevision] = useState(0)
  const [state, setState] = useState<{ client: FarmClient; validate: (value: T) => boolean; path: string | null; data: T | null; error: string; loading: boolean; denied: boolean }>({ client, validate, path, data: null, error: '', loading: Boolean(path), denied: false })
  const context = useRef({ client, path, validate })
  useEffect(() => {
    const controller = new AbortController()
    const sameContext = context.current.client === client && context.current.path === path && context.current.validate === validate
    context.current = { client, path, validate }
    setState(previous => ({ client, validate, path, data: preserveDataOnReload && sameContext && path ? previous.data : null, error: '', loading: Boolean(path), denied: false }))
    if (path) void client.request<T>(path, 'GET', undefined, controller.signal).then(data => {
      if (controller.signal.aborted) return
      if (!validate(data)) throw new Error('资料未完整读取，请重新读取。')
      setState({ client, validate, path, data, error: '', loading: false, denied: false })
    }).catch(reason => { if (!controller.signal.aborted) setState({ client, validate, path, data: null, error: farmError(reason), loading: false, denied: Boolean(reason && typeof reason === 'object' && 'status' in reason && [401, 403].includes(Number(reason.status))) }) })
    return () => controller.abort()
  }, [client, path, revision, validate, preserveDataOnReload])
  const reload = useCallback(() => setRevision(value => value + 1), [])
  return { ...(state.client === client && state.path === path && state.validate === validate ? state : { path, data: null, error: '', loading: Boolean(path), denied: false }), reload }
}
export function QualityReadStatus({ loading, error, reload }: { loading: boolean; error: string; reload: () => void }) {
  return <>{loading && <p role="status">正在读取…</p>}{error && <div role="alert" className="quality-warning">{error}<div className="quality-actions"><Button type="button" onClick={reload}>重新读取</Button></div></div>}</>
}
