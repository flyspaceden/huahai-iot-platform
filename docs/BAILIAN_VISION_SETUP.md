# 百炼说明书识别：开通、配置与验收

日期：2026-09-19。用户已同意选用阿里云百炼北京地域 `qwen3-vl-plus`。
更新：2026-09-20用户改选`qwen3.8-flash`，当前配置示例已更新；下文最初的Qwen3-VL选择仅为历史记录。
PDF/DOCX现新增本地解析候选实现，不经过图片模型，详见`LOCAL_DOCUMENT_PARSING.md`。
本地适配开发与云端启用分别记录；本文不表示已创建Key或已完成真实模型调用。

本批实现状态：百炼适配及admin/worker选择接线已完成；专用与相关回归99项通过。
补齐本地API模式前端构建产物后，全量Python回归1814通过、167跳过（隔离服务等前置条件未启用），Ruff通过。
默认识别开关关闭，无真实密钥、无真实模型调用、无本批线上部署。

## 用户开通步骤

1. 使用现有阿里云账号进入 https://bailian.console.aliyun.com/ 。
2. 地域选择“华北2（北京）”，首次开通时由用户阅读并接受服务协议。
3. 在模型列表中确认 `qwen3-vl-plus` 可调用。无需购买新的ECS、模型训练或专属推理实例。
4. 在API Key页面创建本应用专用Key。测试阶段可使用默认业务空间；如配置自定义权限，仅授权该模型。
5. 妥善保存Key，不通过聊天、截图、Git或云助手命令正文传递。只回复“北京地域Key已创建”。地域/业务空间/模型名称可以反馈，Key必须保密。
6. 调用按量计费；免费额度以控制台为准，不承诺免费。输入图片大小、输出Token上限并不等价于人民币预算。首次真实测试前明确图片和调用次数/费用上限。

北京Key不得与新加坡等地域端点混用。默认空间北京兼容端点为
`https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions`；若控制台给出业务空间端点，使用
`https://<实际业务空间ID>.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions`。
不要自行拼接其他地域，也不使用代理绕过地域限制。IP白名单须先核验服务器实际出口IP，不能拿私网地址当公网出口。

## 工程配置

- 新适配器：`src/huahai_iot/bailian_vision_provider.py`。仅允许明确批准的北京官方域名、固定Chat Completions路径及已选模型。
- 公共构建入口：`build_vision_provider_from_env`，admin能力判断与document worker共享；原Responses调用保留兼容入口。
- 请求使用图片Base64，不要求把原图上传到公开OSS。默认非流式、关闭思考模式、输出JSON、最多4096输出Token、30秒请求超时。
- 保留单页与2–8张有序图片识别，复用图片摘要、批次同组织/同型号和总大小限制。PDF/DOCX仍只是隔离保存，不冒充已支持内容识别。
- 截断、拒绝、工具调用、无效JSON、重复键及不合规范输出全部拒绝；只保存候选草稿，不能直接发布模板、执行代码或改变盒子。
- 超时可能已经计费，不能后台自动重复调用。现有队列的不确定结果策略保持不变。
- 不发送OpenAI专属`store`参数，也不宣称百炼零保留；资料会发往用户明确选定的服务商，保留政策以对应服务条款为准。

### 密钥与服务

密钥目标：`/var/lib/huahai-sensor-config/document/bailian.key`，所有者为
`huahai-document-worker`，权限0400（或0600），不得是符号链接或多硬链接。
由用户在安全输入流程中写入，不能出现在shell历史、云助手命令正文、日志或前端配置。

`deploy/sensor-config/document-worker.env.example`仅含非秘密配置与密钥路径。
实际服务使用既有专用PostgreSQL账号，不能使用数据库root账号替代。
admin只需要相同的视觉能力开关、API类型、端点、模型和Key路径，不复制document worker数据库凭据；admin构造适配器时不读Key、不调用模型。
两处配置需一致：`HUAI_SENSOR_VISION_API=bailian`，只有准备好后才启用
`HUAI_SENSOR_VISION_ENABLED=true`及`HUAI_SENSOR_DOCUMENT_EXTERNAL_PROCESSING_APPROVED=true`。
未知API类型或缺失配置保持关闭，不静默回退到其他服务商。

## 真实验收顺序

1. 本地伪传输测试通过，代码部署但不开识别开关。
2. 核验用户Key地域/模型权限，安全写入Key，仅检查元数据，不打印密钥。
3. 启用document worker及admin能力配置，检查服务和就绪状态。
4. 用用户指定的一组说明书照片做一次受控调用，检查任务成功/费用/原文页序/字段/不确定项。
5. 在后台核对寄存器、字节序、倍率、单位；用已捕获的原始回复验证解码。模型不能替代真实传感器联调。
6. 关闭开关后应仍可手工管理模板，且不能继续排队新的外部识别任务。

## 官方依据

- 开通：https://help.aliyun.com/zh/model-studio/faq-about-alibaba-cloud-model-studio
- API Key及地域：https://help.aliyun.com/zh/model-studio/get-api-key
- 视觉输入：https://help.aliyun.com/zh/model-studio/vision
- JSON输出与结束原因：https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions
