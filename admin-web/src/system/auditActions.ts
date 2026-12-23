/** 操作代码 → 中文，“系统审计”里显示和筛选共用；没列到的照原样显示代码。同一类放一起，下拉里好找。 */
export const auditActions: Record<string, string> = {
  // 登录
  'auth.login': '密码登录', 'auth.phone.login': '短信登录', 'auth.qr.challenge': '打开扫码登录', 'auth.qr.login': '扫码登录', 'auth.logout': '退出登录', 'auth.session.create': '建立登录会话', 'auth.session.bootstrap': '恢复登录', 'auth.session.resolve': '核对登录会话', 'auth.session.extend': '延长登录时间', 'auth.session.rotate': '更新登录会话', 'auth.session.reuse': '旧登录会话被再次使用', 'auth.session.revoke_others': '退出其他设备', 'auth.session.revoke_all': '退出全部设备', 'auth.password.change': '修改密码', 'auth.password.set': '设置密码', 'auth.mfa.challenge': '要求二次验证', 'auth.mfa.verify': '二次验证', 'auth.mfa.recovery.verify': '用恢复码验证', 'auth.mfa.enroll.start': '绑定二次验证前核对密码', 'auth.mfa.enroll.confirm': '绑定二次验证时核对验证码', 'iam.mfa.enroll.start': '开始绑定二次验证', 'iam.mfa.enroll.confirm': '完成绑定二次验证',
  // 账号
  'iam.admin.bootstrap': '创建第一个平台管理员', 'iam.user.create': '新建账号', 'iam.phone.user.create': '用手机号新建账号', 'iam.phone.invite': '邀请手机号加入', 'iam.user.update': '修改账号', 'iam.user.read': '查看账号', 'iam.role.assign': '授予角色', 'iam.function_permissions.replace': '修改功能权限', 'iam.company_permission_owner.replace': '更换公司最高权限人', 'iam.access.maintain': '调整账号权限', 'iam.phone.accept.direct': '接受手机号邀请', 'iam.phone.activate.direct': '启用手机号登录', 'iam.screen_account.create': '新建大屏账号', 'iam.screen_account.update': '修改大屏账号', 'iam.screen_account.password': '重设大屏账号密码', 'role.defaults.update': '修改职责默认权限',
  // 公司和基地
  'organization.open': '开通公司', 'organization.create': '新建公司', 'organization.update': '修改公司', 'organization.transition': '启用或停用公司', 'company.super_admin.add': '添加公司超级管理员', 'company.ai_report_access.update': '开关公司 AI 报告', 'station.create': '新建基地', 'station.update': '修改基地', 'station.transition': '启用或停用基地', 'crop.create': '新建作物', 'crop.update': '修改作物', 'crop.delete': '删除作物',
  // 设备
  'gateway.create': '新建网关', 'gateway.onboarding.create': '登记新网关', 'gateway.onboarding.begin': '开始接入网关', 'gateway.onboarding.lookup': '查找新网关', 'gateway.onboarding.restart': '重新接入网关', 'collection.configuration.point': '设置采集点', 'device.platform.action': '操作平台设备', 'gateway.update': '修改网关', 'gateway.rename': '网关改名', 'gateway.activate': '激活网关', 'gateway.quarantine': '隔离网关', 'gateway.revoke': '撤销网关', 'gateway.credential.register_hash': '登记网关凭据', 'mqtt.request': '设备消息请求', 'mqtt.direct_authorize': '授权设备连接', 'gateway.app_release.create': '发布网关程序', 'gateway.app_release.rollback': '退回网关程序旧版', 'mqtt.credential.extend': '延长设备接入凭据',
  'sensor.create': '新建探头', 'sensor.update': '修改探头', 'sensor.transition': '变更探头状态', 'sensor.calibrate.request': '申请探头标定', 'sensor.calibrate': '探头标定', 'sensor.channel.calibrate': '校准探头通道', 'sensor.initial.create': '登记新探头', 'sensor.configuration.save': '保存探头配置', 'sensor.diagnostic.create': '诊断探头', 'sensor.address.create': '修改探头地址', 'sensor.address.reconcile': '核对探头地址', 'measurement.point.create': '新增测点',
  'sensor.model.request.create': '申请新增型号', 'sensor.model.request.handle': '处理型号申请', 'sensor.document.upload': '上传探头说明书', 'sensor.document.extract.enqueue': '识别探头说明书', 'sensor.document.batch.create': '批量上传探头说明书', 'sensor.document.batch.extract.enqueue': '批量识别探头说明书', 'sensor.template.draft.create': '新建探头模板草稿', 'sensor.template.draft.update': '修改探头模板草稿', 'sensor.template.draft.discard': '丢弃探头模板草稿', 'sensor.template.draft.publish': '发布探头模板', 'sensor.model.platform.put': '登记平台型号', 'sensor.model.platform.edit': '修改平台型号',
  // 进出货
  'stock.model.create': '新建库存型号', 'stock.model.update': '修改库存型号', 'stock.part.adjust': '调整配件数量', 'stock.device.update': '修改库存设备', 'stock.device.state': '变更库存设备状态', 'stock.customer.create': '新建客户', 'stock.customer.update': '修改客户', 'stock.receipt.create': '登记进货', 'stock.receipt.update': '修改进货单', 'stock.receipt.void': '作废进货单', 'stock.shipment.create': '登记出库', 'stock.shipment.update': '修改出库单', 'stock.shipment.void': '作废出库单', 'stock.document.create': '上传进出货单据', 'stock.document.file': '上传单据图片', 'stock.write': '改进出货（没权限）', 'stock.document.submit': '识别进出货单据', 'stock.document.retry': '重新识别单据', 'stock.document.discard': '丢弃进出货单据',
  // 收费
  'billing.order.create': '新建会员订单', 'billing.order.confirm': '确认会员到账', 'billing.order.cancel': '取消会员订单', 'billing.order.refund': '会员订单退款', 'billing.object.save': '修改计费塘和地块', 'billing.grant.create': '赠送或重置额度', 'billing.promotion.save': '修改优惠活动', 'billing.category.save': '修改计费类别', 'billing.feature.save': '修改 AI 功能收费', 'billing.model.save': '修改模型价格', 'billing.setting.save': '修改收费参数',
  // 保险公司
  'insurer.create': '新建保险公司', 'insurer.update': '修改保险公司', 'insurer.member.add': '添加保险公司人员', 'insurer.member.update': '修改保险公司人员', 'insurer.member.unbind_wechat': '解绑保险公司人员微信', 'insurer.grant.save': '修改保险授权', 'insurer.grant.revoke': '撤销保险授权', 'insurer.grant.insured': '登记承保情况', 'insurer.display.create': '新建保险公司大屏', 'insurer.display.update': '修改保险公司大屏', 'insurer.display.password': '重设保险公司大屏密码', 'insurer.camera_access.update': '开关保险公司看摄像头', 'insurer.ai_report.regenerate': '重新生成承保报告',
  // 批次、检测、审批
  'batch.create': '新建批次', 'batch.update': '修改批次', 'batch.transition': '变更批次状态', 'batch.cancel': '取消批次', 'inspection.create': '新建检测档案', 'inspection.attachment.register': '登记检测附件', 'inspection.finalize': '检测档案定稿', 'inspection.revise': '修订检测档案', 'inspection.cancel': '取消检测档案',
  'change_request.create': '新建申请', 'change_request.submit': '提交申请', 'change_request.review': '审核申请', 'change_request.apply': '应用申请', 'metric.change.create': '申请指标变更', 'metric.change.review': '审核指标变更', 'metric.change.apply': '应用指标变更', 'telemetry.correct.create': '申请遥测更正', 'telemetry.correct.review': '审核遥测更正', 'telemetry.correct.revoke': '撤销遥测更正', 'advice.review': '审核建议', 'advice.expire': '建议到期',
  // 投喂控制和安全事件
  'feeding.plan.create': '新建投喂计划', 'feeding.plan.submit': '提交投喂计划', 'feeding.plan.review': '审核投喂计划', 'feeding.command.prepare': '准备投喂指令', 'feeding.safety_lock.create': '锁定投喂', 'feeding.safety_lock.release_request': '申请解除投喂锁定', 'feeding.safety_lock.release': '解除投喂锁定',
  'alert.ack': '确认安全事件', 'alert.resolve': '处置安全事件', 'alert.suppress': '抑制安全事件',
  // 平台
  'platform.setting.update': '修改平台设置', 'platform.settings.update': '改平台设置（没权限）', 'aquaculture-real.write': '修改养殖接入配置', 'screen.configure': '设置大屏', 'screen.publish': '发布大屏', 'screen.rollback': '大屏退回上一版', 'screen.status': '启用或停用大屏', 'screen.template.configure': '设置大屏模板', 'screen.template.publish': '发布大屏模板', 'audit.read': '查看审计', 'system.read': '查看系统状态', 'admin_job.read': '查看后台任务', 'ingest.read': '查看接入消息', 'ingest.rejection.read': '查看被拒收的消息', 'audit.export.create': '导出审计', 'td.cleanup.plan': '计划清理测试数据',
  // 被拒绝和出错的请求
  'scope.read': '查看没权限的资料', 'scope.write': '修改没权限的资料', 'request.origin': '来源不对的请求', 'request.csrf': '校验没通过的请求', 'request.validation': '填写没通过检查', 'request.route': '打开不存在的地址', 'request.write': '没办成的提交', 'request.metadata': '没办成的读写', 'request.insurer_screen': '保险大屏账号打开别的页面', 'request.internal': '服务出错',
}

const areas: Record<string, string> = {
  organization: '公司', company: '公司', station: '基地', iam: '账号', role: '职责', gateway: '网关', sensor: '探头', device: '设备平台', telemetry: '遥测', alert: '安全事件',
  stock: '进出货', billing: '会员收费', insurer: '保险公司', crop: '作物', screen: '大屏', platform: '平台设置',
}
/** 动作的中文名。没单独起名的查看类动作（多半是没权限被拦下的）按对象拼成“查看××” */
export const auditActionName = (code: string): string | undefined => auditActions[code]
  ?? (/\.(read|list|options|quote|preview|search|versions)$/.test(code) && areas[code.split('.')[0]] ? `查看${areas[code.split('.')[0]]}` : undefined)
