// 微信扫码登录的接口封装：http 走后台接口，demo 给假数据（不联网）。
import { request, adoptLoginUser, type ApiUser } from './http'
import type { AuthenticatedUser } from '../types'

export type QrImage = { kind: 'wxacode'; image_base64: string } | { kind: 'text'; text: string }
export type QrChallenge = { challenge_id: string; expires_at: string; poll_after_ms: number; qr: QrImage }
export type QrPoll = { status: 'PENDING' | 'SCANNED' | 'CANCELLED' | 'EXPIRED'; display_name?: string } | { status: 'AUTHENTICATED'; user: AuthenticatedUser }
export interface QrLoginClient {
  create(): Promise<QrChallenge>
  poll(challengeId: string): Promise<QrPoll>
}

type RawPoll = { status: string; display_name?: string; user?: ApiUser }

export const httpQrClient: QrLoginClient = {
  create: () => request<QrChallenge>('/auth/qr/challenges', { method: 'POST', body: '{}' }),
  async poll(challengeId) {
    const raw = await request<RawPoll>(`/auth/qr/challenges/${encodeURIComponent(challengeId)}`)
    if (raw.status === 'AUTHENTICATED') {
      if (!raw.user) throw new Error('AUTH_RESPONSE_INVALID')
      return { status: 'AUTHENTICATED', user: adoptLoginUser(raw.user) }
    }
    if (!['PENDING', 'SCANNED', 'CANCELLED', 'EXPIRED'].includes(raw.status)) throw new Error('AUTH_RESPONSE_INVALID')
    return { status: raw.status as 'PENDING', ...(raw.display_name ? { display_name: raw.display_name } : {}) }
  },
}

/** 演示：不联网。创建后约 4 秒“被扫”，再约 3 秒“确认”，进入演示账号。 */
export function createDemoQrClient(): QrLoginClient {
  const born = new Map<string, number>()
  let seq = 0
  return {
    async create() {
      const id = `demo-${++seq}`
      born.set(id, Date.now())
      return { challenge_id: id, expires_at: new Date(Date.now() + 120_000).toISOString(), poll_after_ms: 1500, qr: { kind: 'text', text: `HUAHAI-LOGIN:DEMO${String(seq).padStart(4, '0')}` } }
    },
    async poll(id) {
      const start = born.get(id)
      if (start === undefined) return { status: 'EXPIRED' }
      const age = Date.now() - start
      if (age > 120_000) return { status: 'EXPIRED' }
      if (age < 4000) return { status: 'PENDING' }
      if (age < 7000) return { status: 'SCANNED', display_name: '陈审核' }
      born.delete(id)
      return { status: 'AUTHENTICATED', user: { displayName: '陈审核', roles: ['VIEWER'] } }
    },
  }
}
