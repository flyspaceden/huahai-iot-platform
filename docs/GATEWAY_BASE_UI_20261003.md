# 基地编号、选择器与档案状态操作

本轮按用户对正式新基地页面的反馈改进管理 UI。基地编号仍由系统生成并作为业务关联键；列表仅缩略显示，鼠标停留可看完整值，“复制”写入完整原编号。复制被拒绝时提供只读完整编号手动复制，不假报成功。

所属基地使用自定义组合框/列表：基地名称突出、地址分行、选中项有标记；保留省市区和名称/详细地址筛选。已选基地卡单独显示完整名称、地址和档案状态，始终与实际 selected ID 和安装上下文绑定。键盘上下/Home/End/Enter/Escape/Tab及外部点击可操作；菜单按实际可用视口整体限制高度，短窗口可上开，resize/外部滚动关闭，列表内部滚动保持。

基地列表“档案状态”列直接提供启用/未启用开关，角色与原服务端站点范围保持。调用既有 `/stations/{code}/transition`，带原版本、If-Match及幂等键；不乐观假报成功。未知/网络失败保留同一次尝试，已刷新确认的新版本不会被迟到失败误报为旧请求重试。仍有已启用网关的基地不能直接停用；所属主体须先启用。维护态保留高级维护入口；只读和 demo 禁用开关。启用档案不改变数据来源、遥测质量或盒子程序。

前端 43 文件 291 项通过，TypeScript/API生产构建通过。独立审查提出并修复移动端编号 grid 位置、菜单总高度预算、已对账后迟到失败的反向重试风险及明确业务拒绝分类；无剩余 High/Medium。实际浏览器检查 390px 无横向溢出、开关44px触控范围，900×400菜单上下边界在视口内。

## 限定静态发布

候选8文件清单 SHA256：`0dcf05650f3b5cb3465851386bf022b69b5eb7bf128661146a58595799f3bddf`，由另一 Agent 独立核验与生产构建相同，引用完整。网站-only wrapper仅允许edge、完整清单/hash/引用检查，校验原已审核的34b… manifest与备份/回退helper后调用静态发布路径。旧hash资产保留，首页原子切换，失败还原原首页；不修改数据库、管理服务、Nginx或设备。

网站已输出 STATION_EDGE_PREFLIGHT_PASS / STATION_EDGE_DEPLOY_PASS。备份 `/data/backups/huahai-station-ui-20261003-edge/index-before.html` 保留原首页；没有重启管理 API 或 IoT 服务。正式登录态入口 HTML 与本次生产构建相同，10 项既有页面/API读取通过，匿名接口仍401。“阳江永兴水产”的列表/详情完整地址相同，状态仍INACTIVE；未替用户启用或停用真实基地。

正式浏览器确认自定义下拉名称/地址分行、选择后完整名称地址卡，保存 `runtime/station-ui-20261003/online-selected-base.png`。正式基地页确认“档案状态”栏的开关可见且为未启用，编号缩略与复制按钮可见，完整编号仍保存在 title 中，保存 `online-base-status-copy.png`。复制的完整 writeText 参数及拒绝回退已在单元测试通过；正式按钮返回“已复制”。浏览器控制工具的虚拟剪贴板独立于页面 Clipboard API，读取为空，自动粘贴回读未作为通过证据；没有据此猜测性改写复制实现。测试未改变基地档案。


## 串口选择无结果的中文指引

用户现场Mac通过Chrome点击检测，收到requestPort的NotFoundError，且未看到设备窗口。只读设备列表存在USB串口候选 `/dev/cu.usbserial-140`；用户报告Chrome154 arm64。尚不能断言用户取消、固件故障或浏览器问题已解决，仍需本机Chrome普通窗口确认选择面板。

本轮仅在requestPort阶段把NotFoundError改成中性中文，保留cause：未取得已选串口，检测未开始；可重新选设备，未见窗口/空列表则保留档案核对本机识别。SecurityError与选中后open阶段NotFound不误映射。初始DRAFT/DETECTED且无probe时提示设备选择流程，安装/READY不提示重选。

44文件294项全量、15项驱动真实命令模拟/选择阶段/UI定向与API生产构建通过，独立只读源与候选审查通过。8文件静态候选SHA256 `42bf4e0b8ce11d85edca087c5e6e5afd2d8d4d544e9b81bc98614b39982271a5`；已正式静态发布 STATION_EDGE_DEPLOY_PASS，备份 `/data/backups/huahai-serial-selection-help-20261003-edge/index-before.html`。随后用户现场实际完成设备选择与ED1 V2/厂商2.1.6检测；原无窗口最初原因未据此猜测，安装/身份/数据仍另行验收。
