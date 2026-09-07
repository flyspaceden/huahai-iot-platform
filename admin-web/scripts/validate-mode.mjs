const mode = process.env.VITE_ADMIN_MODE
if (mode !== 'demo' && mode !== 'api') {
  console.error('Set VITE_ADMIN_MODE=demo for an isolated demo build or VITE_ADMIN_MODE=api for the real admin API build.')
  process.exit(2)
}
