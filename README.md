# VideoAtlas

视频理解与学习工作台。将课程、技术分享和相关课件整理为可检索的知识资料，生成笔记、大纲、自测题和观点梳理，并围绕视频持续答疑。回答附带视频时间点或课件页码，可直接回到原文核对。

## 功能

- 课程资料库：视频、PDF、SRT/VTT字幕，账号与资料权限管理。
- 分片上传：文件与分片SHA-256校验、断点续传、合并幂等、S3对象存储及范围播放。
- 视频解析：媒体流预检、有界 ASR/OCR 流水线、片段预览、时间戳与课件页码索引，支持无音轨的课件型视频。首次解析期间可搜索已识别的语音并按时间戳跳转。
- 学习资料：逐批整理全文，生成概览、知识大纲、学习笔记、自测题及观点审查；保存编辑历史，导出Markdown。
- 学习答疑：课程或单份资料范围检索、相邻语音窗口、有限覆盖补查、多轮会话、补充解释、引用定位和流式回答；片段不足时提供明确提示。
- 画面答疑：按问题读取视频原始帧，结合语音与画面文字回答；指定时间点取证，引用可打开对应原图并返回视频位置。
- 内容修订：人工纠正转写/OCR，版本与重建任务原子提交，历史笔记保留其来源版本；重复文本复用向量缓存。
- 任务管理：异步受理、阶段进度、取消重试、租约恢复、重复请求与陈旧结果拦截。
- 模型管理：问答与批量任务分级调度、共享模型并发上限、上下文与输出限制、有限退避重试、费用预留与累计预算。
- MCP知识工具：课程列表、课程检索、资料文字和学习笔记读取。

## 技术栈

Java 17、Spring Boot、Spring Security/JWT、Spring JDBC、MySQL、Redis、RocketMQ、S3兼容存储；Python 3.12、FastAPI、LangGraph、Faster-Whisper、RapidOCR、FastEmbed、Qdrant、SQLite FTS5、FFmpeg；原生JavaScript、esbuild。

```mermaid
flowchart LR
    U[浏览器] --> J[Java API / 工作台]
    J --> D[(MySQL)]
    J --> R[(Redis)]
    J --> O[(S3素材)]
    D --> Q[Outbox / RocketMQ]
    Q --> W[Python Worker]
    W --> M[语音 / 画面文字 / PDF]
    M --> V[向量 + 词项检索]
    W --> A[LangGraph / DeepSeek]
    A --> V
    W --> J
```

## 本地运行

准备JDK 17或21、Maven、Node.js、Python 3.12、uv、FFmpeg和Docker Desktop。默认使用CPU；Docker Compose启动MySQL、Redis、RocketMQ、S3和Qdrant。首次准备会下载依赖与本地模型。

在项目目录执行：

```powershell
Copy-Item .env.example .env
uv sync --project worker --index-url https://pypi.tuna.tsinghua.edu.cn/simple
```

在`.env`填写`DEEPSEEK_API_KEY`，将`LIVE_MODEL_ENABLED`设为`true`。随后启动：

```powershell
.\scripts\apps-start.ps1
```

打开启动输出中的工作台地址（默认 **http://127.0.0.1:8096**），注册账号、新建课程并上传资料。处理过程中可以继续操作页面，在“任务进度”中查看阶段或取消任务。

Windows若预留了默认端口，可在`.env`设置`ATLAS_PORT=18096`、`ATLAS_CONTROL_URL=http://127.0.0.1:18096`、`ATLAS_WORKER_PORT=18097`、`ATLAS_WORKER=http://127.0.0.1:18097`。启动、验证及容器宿主机映射均读取本地配置。

日常启动可以使用`-SkipBuild -SkipModels`复用已有构建与模型。停止应用及中间件：

```powershell
.\scripts\apps-stop.ps1
```

数据、模型与运行日志位于`.local/`；本地配置位于`.env`。默认单文件上限2GiB、视频时长上限2小时、PDF上限200页、媒体处理并发为1，可在配置与对应限制中调整。

`MEDIA_PARALLEL`控制单个视频的语音/画面分支；`ASR_CPU_THREADS`默认2，`MODEL_WORKERS`控制共享模型调用并发（默认1）。替换Embedding权重时同步调整`EMBEDDING_REVISION`并重新索引；文档向量缓存默认最多20,000条，已发布历史索引保留供来源回看。

### GPU语音识别

Windows原生worker可在`.env`设置`ASR_DEVICE=cuda`，使用NVIDIA GPU进行语音识别；默认`cpu`。CUDA模式使用INT8/FP16混合计算，保留原模型与beam设置。Windows需要CUDA12的cuBLAS与cuDNN9运行库，可以放在项目本地目录：

```powershell
uv pip install --python worker/.venv/Scripts/python.exe --target .local/gpu-runtime --no-deps nvidia-cublas-cu12==12.6.4.1 nvidia-cudnn-cu12==9.10.2.21
```

随后设置`ASR_CUDA_LIBRARIES=.local/gpu-runtime`。相对路径从项目根目录解析；运行库只加入worker进程的库查找路径。同一数据目录下GPU语音任务串行准入，默认要求至少1024MiB空闲显存，可通过`ASR_GPU_MIN_FREE_MIB`调整。切换设备会使用新的解析缓存身份；GPU不可用时会报告错误，可改回`cpu`后重试。Compose默认使用CPU。

### Windows画面文字识别

`OCR_STREAMING=true`可让已生成的关键帧立即进入OCR，抽帧与识别重叠执行。定时抽帧和场景抽帧保持原采样策略；同一画面在不同时间出现时保留时间定位，并复用已识别文字。

Windows原生worker还可通过DirectML加速文字识别，文字检测和方向分类继续使用CPU。先按上面的启动准备步骤下载本地模型，再列出显卡并准备隔离运行库：

```powershell
.\worker\.venv\Scripts\python.exe .\scripts\windows_gpu_adapters.py
.\scripts\prepare-ocr-runtime.ps1 -Device 0
```

把`Device`换成显卡列表中的目标序号，在`.env`设置：

```ini
OCR_STREAMING=true
OCR_DEVICE=dml
OCR_DML_RUNTIME=.local/ocr-runtime
OCR_DML_DEVICE=0
```

DirectML使用单独的短生命周期OCR进程，避免替换Embedding使用的ONNX Runtime；同一数据目录内串行准入。每次资料解析结束或取消后关闭OCR进程。启动和单帧识别分别限制为60秒和90秒，并检查进程树内存及系统剩余内存；输入PNG最多16MiB、2500万像素。设备不可用时报告明确错误，可将`OCR_DEVICE`改回`cpu`后重试。模板和Linux Compose使用CPU。

### 模型用量恢复

模型返回用量后，worker先将计数写入`.local/worker/usage/<控制面地址摘要>/usage-receipts.sqlite`，再结算费用。网络故障时保留回执、退避重放；重启后继续按原调用ID结算。永久冲突进入`REVIEW`供核查。回执按控制面地址隔离，只包含调用ID和用量计数；未收到用量的请求继续保留费用预留。迁移控制面地址时，应核对原账务数据库后迁移对应回执目录。worker指标`videoatlas_usage_receipts`与`videoatlas_usage_receipt_oldest_seconds`可观察待处理数量及最老回执年龄。

## 验证与开发

```powershell
.\scripts\verify.ps1             # Java / Python / 网页测试与构建
.\scripts\verify.ps1 -MySql      # 额外执行隔离MySQL测试库中的同组契约
```

运行中的完整产品可用`scripts/integration.py`验证；`scripts/faults.py`检查专用中间件与worker的故障恢复，`scripts/media_checks.py`检查无音轨与损坏素材处理。

工程设计、接口和验证记录见[docs](docs/)。

## 可选组件与容器部署

检索对照可启动`search`组的Elasticsearch；观测看板使用`observability`组，平时按需开启：

```powershell
docker compose --env-file .env -f infra/compose.yml --profile search up -d elasticsearch
.\scripts\observability.ps1 -Action start
.\scripts\observability.ps1 -Action stop
```

Grafana地址为`http://127.0.0.1:19300/d/videoatlas`。ES检索的启用配置、RRF与重排对照见[检索与能力路由](docs/RETRIEVAL_AND_SKILLS.md)。

应用也提供Java与Python镜像。先完成依赖、模型准备和应用构建，再停止本机应用进程并启用容器入口：

```powershell
.\scripts\apps-stop.ps1 -NativeOnly
docker compose --env-file .env -f infra/compose.yml -f infra/compose.apps.yml build control worker
docker compose --env-file .env -f infra/compose.yml -f infra/compose.apps.yml up -d
```

容器工作台的宿主机端口读取`ATLAS_PORT`（默认8096），数据沿用`.local`目录；broker在容器网络中使用容器地址。切回本机运行时先停止容器应用，再使用`apps-start.ps1`恢复本机入口。
