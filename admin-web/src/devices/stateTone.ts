// 盒子和探头状态的颜色，只在这里定。
import type { Tone } from '../design'
import type { BoxState, ProbeState } from './devices.api'

const TONES: Record<BoxState | ProbeState, Tone> = {
  SCRAPPED: 'neutral', INSTALLING: 'info', ACCESS_STOPPED: 'crit', NOT_INSTALLED: 'neutral', OFFLINE: 'crit', DELAYED: 'warn',
  NO_PROBE: 'info', NEEDS_REVIEW: 'warn', PROBE_NO_DATA: 'crit', NORMAL: 'ok', NO_DATA: 'crit', DISABLED: 'neutral',
}
export const stateTone = (state: BoxState | ProbeState): Tone => TONES[state] ?? 'neutral'
