# 现行通道目录 SQL160：发布候选

当前状态：**2026-11-08已通过正式完整回滚预演并独立COMMITTED，fresh定义／属性／PG版本与90契约检查通过。正式未执行反向回退；原定义、反向SQL与回执已保全。** SQL文件保留原“Local proposal”注释以维持已审字节；该注释描述来源，本页描述实际阶段。

SQL160只调整 `farm.screen_pond_current_channels(uuid)`：先确定当前已报告且技术一致的配置，再展开原legacy JSON。权限、公司／塘范围、字段、排序与256通道上限保持；不改变采样值、原始数据、角色或服务，不新增索引，不重建历史缓存。

正式文件：[160_current_channel_legacy_barrier.sql](../sql/postgresql/farm/160_current_channel_legacy_barrier.sql)，SHA256 `7ac58d0bfa33222ca4aaf5a656f5ca1c1baf40bad91f3ecb4af758a73220e959`。旧／新完整函数定义MD5分别为 `f548c0861564996eb0207d025457f563`、`1a0b08f5158273fef3e7fe7b1b8bbc04`。该函数不是90项历史合同依赖，候选期间合同保持有效。

本地专用克隆的17项配置通道、legacy正例4项及范围反例完整JSON相等；同一快照暖查询中位49.5→30.8ms。身份为owner-origin API降会话，不是正常密码LOGIN；没有把该数字视为正式2核SLA，也没有宣称整个3.044s请求或主要1.418s latest读取已解决。

一次授权的正式READ ONLY基线确认：PostgreSQL16.15，旧定义MD5匹配，owner/ACL/声明与配置已保存，90合同有效。该读取只核系统目录元数据，不是新发布驱动的正式DDL验收。

Root独审私有驱动后，按独立阶段执行：保存新root0700目录中的旧完整定义、全部属性、正／反向SQL与事务意图；完整forward执行后ROLLBACK，fresh旧定义／属性／90复核；独立显式apply才COMMIT，再fresh新定义／属性／90复核。原250ms锁、5s语句限额仅用于该安装连接；不延长业务查询超时，不dump或停服务。

反向仅允许精确新定义恢复为保存的旧定义，保持全部非body属性；反向SQL SHA256 `faf320b4a20a090ff80ab0d8aef92f8a1392e75b08577de8b0918a77081014c1`。SSH或提交结果未知时保留意图，不自动重发或补偿；只读status显示旧／新／其它定义、属性／合同与本次在途事务，由Root判断后续。

正式性能与客户端验收待Root在实际正常会话中完成；本页不得作为已部署证据。
