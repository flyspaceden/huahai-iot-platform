// The browser build intentionally has no Node globals. This declaration is
// limited to the real Web Crypto implementation used by Vitest fixtures.
declare module 'node:crypto' {
  export function createHash(algorithm: string): { update(data: string | Uint8Array): { digest(encoding: 'hex'): string } }
  export const webcrypto: Crypto
  export const constants: { RSA_PKCS1_OAEP_PADDING: number }
  type PrivateKey = { readonly type: 'private' }
  export function generateKeyPairSync(type: 'rsa', options: { modulusLength: number }): { publicKey: { export(options: { type: 'spki'; format: 'der' }): { toString(encoding: 'base64'): string } }; privateKey: PrivateKey }
  export function privateDecrypt(options: { key: PrivateKey; padding: number; oaepHash: string; oaepLabel: Uint8Array }, data: Uint8Array): { toString(encoding: 'utf8'): string }
}
