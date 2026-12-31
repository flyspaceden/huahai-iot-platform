// @vitest-environment node
// 网页加密的密码，用另一套实现（node:crypto）按约定的哈希和标签解开。
import { Buffer } from 'node:buffer'
import { constants, generateKeyPairSync, privateDecrypt } from 'node:crypto'
import { sealPassword } from './networkSeal'

const GATEWAY = 'A0000000-0000-4000-8000-00000000000B', OTHER = 'a0000000-0000-4000-8000-00000000000c'
const { publicKey, privateKey } = generateKeyPairSync('rsa', { modulusLength: 3072 })
const spki = publicKey.export({ type: 'spki', format: 'der' }).toString('base64')
const opened = (sealed: string, gateway: string) => privateDecrypt({
  key: privateKey, padding: constants.RSA_PKCS1_OAEP_PADDING, oaepHash: 'sha256', oaepLabel: new TextEncoder().encode('HH-NETWORK-SETTINGS-v1\n' + gateway),
}, Buffer.from(sealed, 'base64')).toString('utf8')

it('test_sealed_opens_with_node_crypto_using_same_label_and_hash', async () => {
  const sealed = await sealPassword(spki, GATEWAY, 'test-pass-01')
  expect(Buffer.from(sealed, 'base64')).toHaveLength(384)
  expect(opened(sealed, GATEWAY.toLowerCase())).toBe('test-pass-01')
  expect(() => opened(sealed, OTHER)).toThrow()
})
