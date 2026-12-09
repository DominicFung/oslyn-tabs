/**
 * Space turns the chart page. A focused button or checkbox also activates on
 * Space (the click is the keyup default), so Train me / Follow me would stop
 * as the page turns. Cancel that default, and drop focus after a pointer toggle.
 */

const TEXT_ENTRY = new Set([
  '', 'text', 'search', 'email', 'password', 'url', 'tel', 'number',
  'date', 'time', 'datetime-local', 'month', 'week', 'color',
])

const ACTIVATOR = 'button, input, textarea, select, [role="button"], [role="checkbox"], [role="radio"], [role="switch"]'

type KeyTarget = {
  tagName?: string
  type?: string
  isContentEditable?: boolean
  getAttribute?: (name: string) => string | null
  closest?: (selector: string) => KeyTarget | null
}

function controlOf(target: EventTarget | null): KeyTarget | null {
  if (!target || typeof target !== 'object') return null
  const start = target as KeyTarget
  if (start.isContentEditable) return null
  if (typeof start.closest === 'function') {
    const host = start.closest(ACTIVATOR)
    if (host) return host
  }
  if (typeof start.tagName === 'string' || typeof start.getAttribute === 'function') return start
  return null
}

/** True when Space would click or toggle this focused control. Text fields are left alone. */
export function spaceActivatesFocusedControl(target: EventTarget | null): boolean {
  const el = controlOf(target)
  if (!el) return false
  const tag = (el.tagName || '').toUpperCase()
  if (tag === 'TEXTAREA' || tag === 'SELECT') return false
  if (tag === 'INPUT') {
    const raw = (el.type || el.getAttribute?.('type') || 'text').toLowerCase()
    return !TEXT_ENTRY.has(raw)
  }
  if (tag === 'BUTTON') return true
  const role = (el.getAttribute?.('role') || '').toLowerCase()
  return role === 'button' || role === 'checkbox' || role === 'radio' || role === 'switch'
}

export type SlideKeyEffect =
  | { type: 'prev' }
  | { type: 'next', manual: boolean }
  | { type: 'stay' }

/** Arrow keys are manual corrections. Space only turns the page. */
export function slideKeyEffect(code: string, page: number, pageCount: number): SlideKeyEffect {
  if (code === 'ArrowLeft') return page > 0 ? { type: 'prev' } : { type: 'stay' }
  if ((code === 'ArrowRight' || code === 'Space') && pageCount - 1 > page) {
    return { type: 'next', manual: code === 'ArrowRight' }
  }
  return { type: 'stay' }
}

export function guardSlideKey(
  event: { code: string, target: EventTarget | null, preventDefault: () => void },
  page: number,
  pageCount: number,
): SlideKeyEffect {
  if (event.code === 'Space' && spaceActivatesFocusedControl(event.target)) event.preventDefault()
  return slideKeyEffect(event.code, page, pageCount)
}

/** A pointer click should not move focus onto a recording or listening toggle. */
export function avoidToggleFocus(event: { button?: number, preventDefault: () => void }) {
  if (event.button != null && event.button !== 0) return
  event.preventDefault()
}

export function blurAfterToggle(target: EventTarget | null) {
  if (!target || typeof target !== 'object') return
  const blur = (target as { blur?: unknown }).blur
  if (typeof blur === 'function') blur.call(target)
}
