// 485 的显示名和各处取“哪一路”的小工具：机身端子上印的字只写在这里。
import type { CollectionConfig } from './SensorConfigurationWorkspace'

const PORTS = ['rs485-1', 'rs485-2']
const LABELS = ['485 第 1 路（A1/B1）', '485 第 2 路（A2/B2）']

/** 只有一路的盒子都叫“485”（现场有 rs485、rs485-1 两种名字）；多路按机身端子叫，其他名字原样返回。 */
export function busName(busId: string, busCount: number): string {
  return busCount === 1 ? '485' : LABELS[PORTS.indexOf(busId)] ?? busId
}

/** 读数、通道资料里没有“这台盒子有几路”时：按同一台盒子出现过的几路推算，出现第 2 路就至少有两路。 */
export function busCountFrom(busId: string, seen: unknown[] = []): number {
  return Math.max(new Set([busId, ...seen].filter(id => typeof id === 'string' && id.trim())).size, PORTS.indexOf(busId) + 1)
}

/** 盒子还没有配置时的空配置：有几路由服务端给；旧后端不给时按一路。 */
export function emptyConfiguration(nodeId: string, busIds: string[] = PORTS.slice(0, 1)): CollectionConfig {
  return { node_id: nodeId, buses: busIds.map(bus_id => ({ bus_id, baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 })), devices: [] }
}

/** 只有一路时就是它；多路返回空，由用户选。 */
export function soleBus(config: { buses: Array<{ bus_id: string }> }): string {
  return config.buses.length === 1 ? config.buses[0].bus_id : ''
}

/** 目标盒子一份采集配置都没有时的提示：先存一次通信参数，盒子就有了配置，不需要手边另有一只探头。 */
export const NO_CONFIG_TARGET = '这台盒子还没有采集配置。请先到“传感器采集配置”选中它，点“设置总线通信参数”保存一次，再回来换。'
