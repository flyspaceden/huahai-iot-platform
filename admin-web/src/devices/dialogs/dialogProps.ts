import type { FarmClient } from '../../api/farm'
import type { BoxDetail, ProbeDetail, WorkOrder } from '../devices.api'

export type Done = { pending: boolean; /** 用 USB 写进盒子的是第几版联网设置。 */ written?: number; /** 程序换完（或没换成）就收起这句话。 */ upgrade?: boolean }
/** 盒子页所有弹窗同一套入参。 */
export type BoxDialogProps = {
  client: FarmClient; org: string; detail: BoxDetail
  /** 针对哪只探头；探头的弹窗必给。 */
  probe?: ProbeDetail
  /** 从哪张维修单过来的：拆回或报废按结果选好，换新盒子带上单号。 */
  order?: WorkOrder
  onClose(): void
  /** 做完了：盒子页关掉弹窗、显示这句话、重读资料。pending：设置已登记，盒子还没收到；usb：插 USB 写进盒子了，等它重启后报上来。 */
  onDone(message: string, result?: Done): void
}
