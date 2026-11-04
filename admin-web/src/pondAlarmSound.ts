/** 仅在用户点击后启用。声音是当前浏览器的提醒，不代表人员已读。 */
export class PondAlarmSound {
  private context: AudioContext | null = null
  private playing = new Set<OscillatorNode>()
  async enable() {
    const Constructor = window.AudioContext
    if (!Constructor) throw new Error('此浏览器不支持声音提醒')
    if (!this.context || this.context.state === 'closed') this.context = new Constructor()
    await this.context.resume()
    if (this.context.state !== 'running') throw new Error('声音未开启，请再次点击')
  }
  play() {
    const context = this.context
    if (!context || context.state !== 'running') return false
    this.stop()
    const at = context.currentTime
    for (let index = 0; index < 3; index += 1) {
      const oscillator = context.createOscillator(), gain = context.createGain()
      oscillator.type = 'sine'; oscillator.frequency.value = index % 2 ? 960 : 720
      gain.gain.setValueAtTime(0, at + index * .28)
      gain.gain.linearRampToValueAtTime(.16, at + index * .28 + .015)
      gain.gain.linearRampToValueAtTime(0, at + index * .28 + .22)
      oscillator.connect(gain); gain.connect(context.destination)
      this.playing.add(oscillator)
      oscillator.onended = () => { this.playing.delete(oscillator); oscillator.disconnect(); gain.disconnect() }
      oscillator.start(at + index * .28); oscillator.stop(at + index * .28 + .24)
    }
    return true
  }
  stop() {
    for (const oscillator of this.playing) { try { oscillator.stop() } catch { /* 已结束的提示音无需再次停止。 */ } }
    this.playing.clear()
  }
  close() { this.stop(); const context = this.context; this.context = null; if (context && context.state !== 'closed') void context.close().catch(() => {}) }
}
