// The browser build intentionally has no Node globals. This declaration is
// limited to the real Web Crypto implementation used by Vitest fixtures.
declare module 'node:crypto' {
  export const webcrypto: Crypto
}
