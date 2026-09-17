# 大屏动态基地与真实温度验收

用户后台截图已看到yangjiang_field_01温度28.7、来源设备采集，盒子已多次STORED。
大屏下拉仅十基地，根因是app.js的apiStationSiteKeys固定列表和sites被冻结；
applyLiveStationCatalog对新基地直接return，非数据库缺少温度数据。

修复：接口目录动态注册新基地、创建安全文本下拉选项、维护独立station_code映射。
不复用yangjiang_station_01模拟数据；无经纬度不写0,0或虚构地图点，显示地图坐标未设置。
SUSPECT的“数据待核验”与新鲜度分开，避免待核验误判为数据延迟。
新基地当前通过下拉选择；本轮未为新基地自动生成地图按钮。

## 发布及验证

- 线上app.js基线与本地原版本一致：15931973a32f530ca6420d5e27a4fab9fe5d7972ffbf83efac356c4edb2f66f4。
- 仅改/www/wwwroot/huahainongke.com/screen/app.js和index.html的脚本版本参数。
- 当前app.js SHA256：d6ca12c41e67bcb16fd8e7e4bca225f30acbf48c187fcbb37bedabb2483a83b9。
- 版本参数20260917-dynamic-sites2；备份/data/backups/huahai-screen-catalog-20260917及-v2。
- 没有改Nginx口令保护、数据库、现有模拟记录或水产预警代码。
- 动态目录DOM测试、分页、共享水产预警DOM回归通过；静态检查37/37。
- 登录状态下实际刷新/screen/，下拉出现阳江设备联调点。
- 实际选择后显示土壤温度29.2℃，随后29.1℃，数据新鲜、数据待核验、最近观测刚刚。
  后台同一现场基地传感器页面也读取29.1℃；没有宣称两个UI瞬间快照的采样时间完全一致。
- 地图坐标未设置，不把模拟阳江城市坐标当成真实设备GPS。

## 湿度说明与操作

用户要求按说明书，重新查看原图f2199a53：产品简介定义为土壤水分体积百分比，
参数表%RH存在矛盾。明确采用前者，保留文档不一致记录，继续以未标定质量接入。
后台yj-ed1-soil-moisture已通过正常状态接口启用，当前未读取，未创造标定或观测。
新版main.py双指标采集、每30秒最多8条发布；54项设备测试通过。
outputs/ed1-yangjiang-20260915/main.py已同步；用户只需覆盖main.py，保留Wi-Fi密码和队列。
湿度的实机上传与读数验收仍未完成。
