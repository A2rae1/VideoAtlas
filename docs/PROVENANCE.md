# 实现与依赖来源

2026-11-08。VideoAtlas按视频理解与学习需求编写Java控制面、Python处理/Agent、网页、测试和部署脚本。未把DoVideoAI作为源码底座，未复制其源码、前端资产、测试或文档。

功能与工程思路参考对象为Xiaoc7r/DOVideo-AI，工作区只读参考版本421dcd2e70e5298ff4d719d2ac8cc4f7c063785b。参考范围包括视频长任务异步化、重复处理、分片上传、限流与重试的业务痛点；本项目使用自己的课程/版本/租约/证据/产物数据模型与实现。

依赖版本以control/pom.xml、worker/uv.lock、web/package-lock.json和infra/compose.yml为准。第三方库通过其包管理器获取；浏览器构建保留依赖许可证文本。FFmpeg由用户本机已有安装提供，没有把其发行包复制进源码仓库。

主要实现文档：

- [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper)
- [RapidOCR](https://rapidai.github.io/RapidOCRDocs/main/quickstart/)
- [LangGraph持久化](https://docs.langchain.com/oss/python/langgraph/persistence)
- [DeepSeek API](https://api-docs.deepseek.com/zh-cn/)
- [MCP 2025-06-18传输](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)

工程验证、合成样例、质量审阅和本人理解分别记录。源码存在或工程测试通过不代表用户已掌握；旧RepoLens结果不作为VideoAtlas验收证据。上游许可与本项目独立实现的判断记录保留在本文件，不在产品流程中插入学习状态提示。
