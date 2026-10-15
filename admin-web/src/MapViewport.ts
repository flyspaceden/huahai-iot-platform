import { useEffect, useRef, useState, type PointerEvent } from 'react'

type Point = { x: number; y: number }
type View = Point & { zoom: number }

export function useMapViewport(width: number, height: number, { allowFullViewPan = false } = {}) {
  const svg = useRef<SVGSVGElement>(null)
  const [view, setView] = useState<View>({ x: width / 2, y: height / 2, zoom: 1 })
  const pointers = useRef(new Map<number, Point>())
  const starts = useRef(new Map<number, Point>())
  const gestured = useRef(false)
  const constrain = (v: View): View => {
    const halfWidth = allowFullViewPan ? 0 : width / v.zoom / 2, halfHeight = allowFullViewPan ? 0 : height / v.zoom / 2
    return {zoom:v.zoom,x:Math.max(halfWidth,Math.min(width-halfWidth,v.x)),y:Math.max(halfHeight,Math.min(height-halfHeight,v.y))}
  }
  const world = (point: Point): Point => {
    const matrix = svg.current?.getScreenCTM?.()
    if (matrix && typeof DOMPoint !== 'undefined') return new DOMPoint(point.x, point.y).matrixTransform(matrix.inverse())
    const rect = svg.current?.getBoundingClientRect()
    const scale = Math.min((rect?.width || width) / (width / view.zoom), (rect?.height || height) / (height / view.zoom))
    return { x: view.x + (point.x - (rect?.left || 0) - (rect?.width || width) / 2) / scale, y: view.y + (point.y - (rect?.top || 0) - (rect?.height || height) / 2) / scale }
  }
  const zoomBy = (factor: number, anchor?: Point) => setView(old => {
    const zoom = Math.max(1, Math.min(256, old.zoom * factor)), p = anchor ?? old
    return constrain({ zoom, x: p.x + (old.x - p.x) * old.zoom / zoom, y: p.y + (old.y - p.y) * old.zoom / zoom })
  })
  useEffect(() => {
    const element = svg.current
    if (!element) return
    const wheel = (event: WheelEvent) => { event.preventDefault(); zoomBy(event.deltaY < 0 ? 1.25 : .8, world({ x: event.clientX, y: event.clientY })) }
    element.addEventListener('wheel', wheel, { passive: false })
    return () => element.removeEventListener('wheel', wheel)
  })
  const focus = (points: Point[]) => {
    if (!points.length) return
    const xs = points.map(p => p.x), ys = points.map(p => p.y)
    const left = Math.min(...xs), right = Math.max(...xs), top = Math.min(...ys), bottom = Math.max(...ys)
    const zoom = Math.max(1, Math.min(128, width / Math.max((right - left) * 1.5, width / 128), height / Math.max((bottom - top) * 1.5, height / 128)))
    setView(constrain({ x: (left + right) / 2, y: (top + bottom) / 2, zoom }))
  }
  const onPointerDown = (event: PointerEvent<SVGSVGElement>) => {
    if (event.pointerType === 'mouse' && event.button !== 0) return
    if (!pointers.current.size) gestured.current = false
    pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY })
    starts.current.set(event.pointerId, { x: event.clientX, y: event.clientY })
    if (!(event.target as Element).closest('[role="button"]')) event.currentTarget.setPointerCapture?.(event.pointerId)
  }
  const onPointerMove = (event: PointerEvent<SVGSVGElement>) => {
    const before = pointers.current.get(event.pointerId)
    if (!before) return
    const current = { x: event.clientX, y: event.clientY }
    const other = [...pointers.current.entries()].find(([id]) => id !== event.pointerId)?.[1]
    if (other) {
      const previousDistance = Math.hypot(before.x - other.x, before.y - other.y)
      if (previousDistance > 5) zoomBy(Math.hypot(current.x - other.x, current.y - other.y) / previousDistance, world({ x: (current.x + other.x) / 2, y: (current.y + other.y) / 2 }))
      gestured.current = true
    } else if (gestured.current || Math.hypot(current.x - starts.current.get(event.pointerId)!.x, current.y - starts.current.get(event.pointerId)!.y) > 3) {
      const a = world(before), b = world(current)
      setView(old => constrain({ ...old, x: old.x + a.x - b.x, y: old.y + a.y - b.y }))
      gestured.current = true
    }
    if (gestured.current) event.currentTarget.setPointerCapture?.(event.pointerId)
    pointers.current.set(event.pointerId, current)
  }
  const end = (event: PointerEvent<SVGSVGElement>) => { pointers.current.delete(event.pointerId); starts.current.delete(event.pointerId) }
  return { svg, zoom: view.zoom, isDefault: view.zoom===1 && view.x===width/2 && view.y===height/2, viewBox: `${(view.x - width / view.zoom / 2).toFixed(1)} ${(view.y - height / view.zoom / 2).toFixed(1)} ${(width / view.zoom).toFixed(1)} ${(height / view.zoom).toFixed(1)}`, zoomBy, focus, reset: () => setView({ x: width / 2, y: height / 2, zoom: 1 }), gestured,
    pointerEvents: { onPointerDown, onPointerMove, onPointerUp: end, onPointerCancel: end, onLostPointerCapture: end } }
}

export function clusterMapPoints<T extends Point>(points: T[], distance: number): T[][] {
  const groups: T[][] = []
  const remaining = new Set(points)
  for (const point of points) {
    if (!remaining.delete(point)) continue
    const group = [point]
    for (let i = 0; i < group.length; i++) for (const next of remaining) {
      if (Math.hypot(group[i].x - next.x, group[i].y - next.y) <= distance) { group.push(next); remaining.delete(next) }
    }
    groups.push(group)
  }
  return groups
}
