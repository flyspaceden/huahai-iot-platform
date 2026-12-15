// 型号名单里的两行，值与 sql/baseline/next/130_gateway_hardware_models.sql 相同。
import type { BoxModel } from '../boxModels'

export const ED1: BoxModel = { hardware: 'ED1-V2', vendor_firmware: '2.1.6', display_name: 'ED1 V2', network_mode: 'LTE', uid_source: 'UNIQUE_ID', bus_ids: ['rs485-1'], uname_machine: 'HaaS506-ED1 module V2.1.6 with ESP32S3', min_free_bytes: 524288 }
export const ED2: BoxModel = { hardware: 'ED2-V1', vendor_firmware: '0.1.1', display_name: 'ED2 V1', network_mode: 'WIFI', uid_source: 'WIFI_MAC', bus_ids: ['rs485-1', 'rs485-2'], uname_machine: 'HaaS506-ED2 module V0.1.1 NONE with ESP32S31', min_free_bytes: 1572864 }
