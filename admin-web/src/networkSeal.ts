// WiFi 密码在网页里就加密，平台后台只有“锁”（公钥），打不开。label 绑着盒子号，换一台盒子解不开。
const binary = (text: string) => Uint8Array.from(atob(text), char => char.charCodeAt(0))

/** 返回 base64。出错时只抛固定的话，不带原错误，免得把填的内容带出去。 */
export async function sealPassword(spkiB64: string, gatewayId: string, password: string): Promise<string> {
  try {
    const encoder = new TextEncoder()
    const key = await crypto.subtle.importKey('spki', binary(spkiB64), { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt'])
    const label = encoder.encode('HH-NETWORK-SETTINGS-v1\n' + gatewayId.toLowerCase())
    const sealed = await crypto.subtle.encrypt({ name: 'RSA-OAEP', label }, key, encoder.encode(password))
    return btoa(String.fromCharCode(...new Uint8Array(sealed)))
  } catch {
    throw new Error('密码没有加密成功，没有保存。请用新版 Chrome 或 Edge 再试。')
  }
}
