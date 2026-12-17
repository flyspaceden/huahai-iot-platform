import { useEffect, useRef } from 'react'

/** 隔一会儿读一次；页面在后台时不读，回到前台马上读一次。 */
export function useAutoRefresh(on: boolean, every: number, read: () => void) {
  const latest = useRef(read)
  latest.current = read
  useEffect(() => {
    if (!on) return
    const run = () => { if (!document.hidden) latest.current() }
    const timer = window.setInterval(run, every)
    document.addEventListener('visibilitychange', run)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', run) }
  }, [on, every])
}
