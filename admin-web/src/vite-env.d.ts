/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_FARM_LOCAL_TEST?: string
  readonly VITE_ADMIN_MODE: 'demo' | 'api'
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
