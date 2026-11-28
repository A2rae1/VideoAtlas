# 接口与运行入口

Java工作台`http://127.0.0.1:8096`，Python内部媒体/检索服务`http://127.0.0.1:8097`。业务接口使用注册/登录返回的Bearer JWT；内部worker接口另用本项目内部令牌。

| 方法与路径 | 用途 |
|---|---|
| POST /api/auth/register、/login | 邮箱密码认证 |
| GET /api/me | 当前令牌对应账号信息 |
| GET/POST /api/courses | 课程列表/创建 |
| GET /api/courses/{id}/assets | 素材和当前版本 |
| POST /api/uploads | 创建上传会话；courseId/name/kind/size/parts/sha256 |
| GET /api/uploads/{id} | 已通过校验的分片 |
| PUT /api/uploads/{id}/parts/{part} | 原始二进制；X-Content-SHA256与Content-Length |
| POST /api/uploads/{id}/complete | 合并校验并保存S3对象 |
| POST /api/assets/{id}/process | 提交解析；Idempotency-Key |
| GET /api/assets/{id}/spans?revision=n | 当前或指定历史版本的时序证据；仍核对账号归属 |
| POST /api/assets/{id}/corrections | revision/spanId/text，修订并重建索引 |
| POST /api/assets/{id}/playback | 返回15分钟有效的签名媒体地址 |
| GET /media/{id} | 签名校验、Range与PDF原文件 |
| POST /api/courses/{id}/analysis | mode/goal/可选assetId；Idempotency-Key |
| GET/POST /api/courses/{id}/conversations | 会话列表/创建，可绑定单份资料 |
| GET/POST /api/conversations/{id}/messages | 历史/提交问题；POST需Idempotency-Key |
| GET /api/courses/{id}/jobs | 课程任务 |
| GET /api/jobs/{id} | 状态与结果 |
| GET /api/jobs/{id}/events?after=0 | 带持久事件ID和generation的SSE |
| POST /api/jobs/{id}/cancel、/retry | 取消/重试 |
| GET /api/jobs/{id}/usage | 各次模型请求的Token、延迟、预留/结算上界 |
| GET /api/courses/{id}/artifacts | 学习资料 |
| PUT /api/artifacts/{id} | revision/markdown，乐观锁编辑 |
| GET /api/artifacts/{id}/revisions、/export | 版本历史/Markdown导出 |
| GET /api/budget | 累计费用保守上界及调用计数 |

任务状态为QUEUED→READY→RUNNING→SUCCEEDED/FAILED/CANCELLED。取消、接管与重试改变generation，worker回调必须携带当前worker/generation与有效租约。相同幂等键重放返回同一任务；改变请求正文会返回409。

重新解析READY资料会建立新的revision；同份资料已有活动解析任务时，另一个幂等键不能再创建并行解析。幂等重放不增加版本。INGEST重试允许资料处于UPLOADED状态，但不能重试过期版本。索引按job/generation生成独立index_key，控制面只在有效租约下原子发布READY版本、解析指纹和Embedding型号。人工纠正绑定解析指纹，解析配置变化时保留历史纠正并提示重新核对。

## MCP

`POST /api/mcp`使用同一Bearer JWT；支持协议2025-06-18的无状态Streamable HTTP JSON响应。先initialize，再发送notifications/initialized，后续带`MCP-Protocol-Version: 2025-06-18`；客户端Accept使用`application/json, text/event-stream`。GET返回405，服务不建立推送会话。

发现与调用的方法为tools/list、tools/call；工具为list_courses、search_course、read_transcript、read_learning_material。工具只读取当前账号的资料，检索范围与版本由服务端生成，不接受owner参数，不触发收费模型或写操作。外部Origin被拒绝。客户端可显式配置现有访问令牌。

## 内部服务

Java `/internal/claim`与`/internal/jobs/{id}/{heartbeat,events,complete,fail}`管理worker租约，`/internal/budget/{reserve,settle}`管理费用。Python `/internal/search`供控制面/MCP检索授权清单内的资料，`/health`检查进程。内部令牌只在`.env`与进程环境传递。

Java和Python均提供`GET /internal/metrics`，使用独立的`ATLAS_METRICS_TOKEN` Bearer凭证；该凭证不能调用任务、证据或预算控制接口。观测组通过本机采集桥接向Pushgateway提交过滤后的业务指标，再由Prometheus抓取，Grafana提供5个面板。
