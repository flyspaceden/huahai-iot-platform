import { Drawer } from '../../design'
import type { BoxDialogProps } from './dialogProps'

export function BusParamsDialog({ onClose }: BoxDialogProps) { return <Drawer open title="改通信参数" onClose={onClose} /> }
