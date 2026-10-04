"""Package only the reviewed UI distinction between sampling and hardware writes."""
import build_sensor_inventory_static_release as builder

builder.OUTPUT = builder.ROOT / 'output/address-maintenance-ui-20261003'
builder.REMOTE = '/data/releases/huahai-address-maintenance-ui-20261003'
builder.BACKUP = '/var/backups/huahai-iot-admin-static/address-maintenance-ui-20261003'
builder.OLD_INDEX = '66d30f07bcda3af66183dcbd73a2d8cc1eab7f6e5d10c095ec42eb238213d8a3'

if __name__ == '__main__':
    builder.main()
