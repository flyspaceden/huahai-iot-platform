// The database-backed view is the default, including on the official website.
const local = ['localhost', '127.0.0.1', '::1'].includes(location.hostname);
if (local && new URLSearchParams(location.search).get('alerts') === 'demo') {
  await import('./aquaculture-alert-demo.js?v=20260907-aqua2');
} else {
  await import('./aquaculture-shared.js?v=20260912-business1');
}
