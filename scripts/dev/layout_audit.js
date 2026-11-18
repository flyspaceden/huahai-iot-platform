/*
 * 版面审计：在浏览器里检查当前页面有没有文字撑破、被裁剪却看不到全文、元素重叠、整页横向滚动。
 * 无依赖，可直接粘贴到浏览器控制台，或经 CDP Runtime.evaluate 执行：
 *   - 粘贴整个文件后调用：layoutAudit()            // 审计 document.body
 *   - 或：layoutAudit(document.querySelector('main'), { maxOverlaps: 50 })
 *   - CDP：evaluate(`${fileText}; JSON.stringify(layoutAudit())`)
 * 返回 { overflowing:[{selector,text}], clippedNoTitle:[{selector,text}], overlaps:[{a,b}], pageScrollX:boolean }，
 * 四项都为空/false 才算通过（设计说明 §6.6）。
 */
(function (global) {
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'svg', 'SVG', 'PATH', 'BR', 'HTML', 'BODY', 'OPTION', 'OPTGROUP'])
  const CONTROL_TAGS = new Set(['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON', 'IMG', 'VIDEO', 'CANVAS', 'IFRAME'])
  const SCROLLABLE = new Set(['auto', 'scroll'])
  const CLIPPING = new Set(['hidden', 'clip'])

  /** 短选择器：最多 4 层 tag.class:nth-child(n)，例如 div.ds-card:nth-child(2) > span.ds-truncate:nth-child(1)。 */
  function selectorOf(element) {
    const parts = []
    let node = element
    while (node && node.nodeType === 1 && node.tagName !== 'BODY' && parts.length < 4) {
      let part = node.tagName.toLowerCase()
      if (node.id) { parts.unshift(`${part}#${node.id}`); break }
      const cls = Array.from(node.classList).find(name => !/^(is-|has-)/.test(name))
      if (cls) part += `.${cls}`
      if (node.parentElement) part += `:nth-child(${Array.prototype.indexOf.call(node.parentElement.children, node) + 1})`
      parts.unshift(part)
      node = node.parentElement
    }
    return parts.join(' > ')
  }

  function ownText(element) {
    let text = ''
    for (const child of element.childNodes) if (child.nodeType === 3) text += child.textContent
    return text.replace(/\s+/g, ' ').trim()
  }

  function shortText(element) {
    const text = (element.innerText || element.textContent || element.value || '').replace(/\s+/g, ' ').trim()
    return text.length > 60 ? `${text.slice(0, 57)}…` : text
  }

  /** 读屏专用隐藏（1px 裁剪）或透明的元素不参与审计。 */
  function visible(element, style, rect) {
    if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') return false
    if (Number(style.opacity) === 0) return false
    if (rect.width < 2 || rect.height < 2) return false
    if (style.position === 'absolute' && rect.width <= 1.5 && rect.height <= 1.5) return false
    return true
  }

  /** 位于固定/吸顶层（弹层、吸顶表头、提示）里的元素，重叠是设计行为，不算问题。 */
  function inLayer(element) {
    for (let node = element; node && node.nodeType === 1; node = node.parentElement) {
      const position = getComputedStyle(node).position
      if (position === 'fixed' || position === 'sticky') return true
    }
    return false
  }

  /** 自己或祖先（最多 3 层）有 title / aria-label，悬停或读屏能拿到全文。 */
  function hasFullText(element) {
    for (let node = element, depth = 0; node && node.nodeType === 1 && depth < 4; node = node.parentElement, depth += 1) {
      if (node.getAttribute('title') || node.getAttribute('aria-label')) return true
    }
    return false
  }

  function intersects(a, b) {
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left)
    const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)
    return w > 2 && h > 2
  }

  function layoutAudit(root, options) {
    root = root || document.body
    options = options || {}
    const limit = options.maxItems || 200
    const overflowing = []
    const clippedNoTitle = []
    const overlaps = []
    const leaves = []
    const elements = [root, ...root.querySelectorAll('*')]

    for (const element of elements) {
      if (SKIP_TAGS.has(element.tagName) || element.closest('svg')) continue
      const style = getComputedStyle(element)
      const rect = element.getBoundingClientRect()
      if (!visible(element, style, rect)) continue
      const text = ownText(element)
      const isControl = CONTROL_TAGS.has(element.tagName)
      if ((text || isControl) && !inLayer(element)) leaves.push({ element, rect })
      if (!text || style.display === 'inline' || isControl) continue

      const scrollable = SCROLLABLE.has(style.overflowX) || SCROLLABLE.has(style.overflowY)
      if (scrollable) continue // 自己能滚动（如表格外框），不是问题
      const wide = element.scrollWidth > element.clientWidth + 1
      const tall = element.scrollHeight > element.clientHeight + 1 && CLIPPING.has(style.overflowY)
      if (!wide && !tall) continue
      const clipped = CLIPPING.has(style.overflowX) || CLIPPING.has(style.overflowY)
      const entry = { selector: selectorOf(element), text: shortText(element) }
      if (!clipped) { if (overflowing.length < limit) overflowing.push(entry) }
      else if (!hasFullText(element) && clippedNoTitle.length < limit) clippedNoTitle.push(entry)
    }

    // 重叠：只比较文字叶子与控件，且两者互不包含；按 top 排序后做扫描线，避免 O(n²) 全量比较
    leaves.sort((a, b) => a.rect.top - b.rect.top)
    const maxOverlaps = options.maxOverlaps || limit
    for (let i = 0; i < leaves.length && overlaps.length < maxOverlaps; i += 1) {
      const a = leaves[i]
      for (let j = i + 1; j < leaves.length && leaves[j].rect.top < a.rect.bottom - 2; j += 1) {
        const b = leaves[j]
        if (a.element.contains(b.element) || b.element.contains(a.element)) continue
        if (!intersects(a.rect, b.rect)) continue
        overlaps.push({ a: selectorOf(a.element), b: selectorOf(b.element), text: `${shortText(a.element)} ⟷ ${shortText(b.element)}` })
        if (overlaps.length >= maxOverlaps) break
      }
    }

    const doc = document.documentElement
    const pageScrollX = Math.max(doc.scrollWidth, document.body.scrollWidth) > doc.clientWidth + 1
    return { overflowing, clippedNoTitle, overlaps, pageScrollX }
  }

  global.layoutAudit = layoutAudit
  if (typeof module !== 'undefined' && module.exports) module.exports = layoutAudit
  return layoutAudit
})(typeof window !== 'undefined' ? window : globalThis)
