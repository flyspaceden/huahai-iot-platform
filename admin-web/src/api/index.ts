import { demoAdapter } from './demo'
import { httpAdapter } from './http'
import type { AdminAdapter } from '../types'

const mode = import.meta.env.VITE_ADMIN_MODE
if (mode !== 'demo' && mode !== 'api') throw new Error('VITE_ADMIN_MODE_MUST_BE_EXPLICIT')
if (mode === 'demo' && typeof window !== 'undefined' && window.location.hostname === 'iot-admin.huahainongke.com') {
  throw new Error('DEMO_BUILD_REFUSED_ON_PRODUCTION_HOST')
}

export const adminApi: AdminAdapter = mode === 'demo' ? demoAdapter : httpAdapter
export { AdminRequestError } from './http'
