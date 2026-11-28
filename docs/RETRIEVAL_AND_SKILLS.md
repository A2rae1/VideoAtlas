# 检索与能力路由对照

2026-11-08本机实际执行。数据与结果只描述对应样例，不外推真实用户或任意视频。

## 检索

`eval/retrieval.json`固定32条人工编制教学片段和30条查询，包含中文释义、英文符号、状态码和多要点。`scripts/retrieval_check.py`使用真实CPU多语言Embedding及Elasticsearch 8.19.24，四组方法共享文档、权限、查询和gold片段。

| 方法 | 片段Recall@3均值 | Recall@5均值 | MRR@5 |
|---|---:|---:|---:|
| BM25 | 0.8778 | 1.0000 | 0.8844 |
| 向量 | 0.8500 | 0.9056 | 0.7556 |
| 应用层RRF | 0.9278 | 0.9889 | 0.8567 |
| RRF＋轻量词项特征重排 | 0.9278 | 0.9889 | 0.8567 |

RRF按`sum(1/(60+rank))`融合两个列表，不使用ES付费RRF接口。轻量重排仅比较词项覆盖与已有排名，不是神经CrossEncoder，本组没有额外收益。融合在前三条召回上更好，但不是每项指标都优于BM25；不写“融合全面提升”。BM25/向量单次检索平均19.393/25.001ms，不含查询Embedding，是顺序本地实验，不是产品端到端时延。

两条检索路径均在Top-K前过滤owner/course/asset/revision/index_key；实际验证了相同查询词的其他账号文档和未发布namespace无法进入结果。原始逐查询排名、gold和耗时在`.local/verification/retrieval.json`。

默认运行使用Qdrant＋FTS5与本地向量降级。Elasticsearch位于Compose的`search`可选组：启用后将本地配置`ELASTICSEARCH_URL`设为`http://127.0.0.1:19420`并重启worker；新解析任务同时写入ES，只有完整写入并发布标记的版本使用ES RRF，其余回退默认后端。历史版本要使用ES可重新解析为新版本。停止可选组不影响已有本地证据。配置和使用参考[官方kNN文档](https://www.elastic.co/guide/en/elasticsearch/reference/8.19/knn-search.html)及[Docker文档](https://www.elastic.co/guide/en/elasticsearch/reference/8.19/docker.html)。

## 能力包

`worker/src/videoatlas/skills/`中的5份可信清单定义解释、笔记、大纲、自测和观点审阅能力。路由控制实际执行步骤、可用工具、按需指令和输出校验；无历史时不暴露历史工具。笔记等模式执行全资料分批整理，自测必须有2—4道含解析的问题；不是只换一个提示词标签。

`scripts/skills_compare.py`对同一课程实际运行8对任务：4次问答和4类学习资料。两组各8/8满足引用和输出契约，未做独立语义正确率判断。

| 策略 | 输入Token | 输出Token | 8任务合计秒 |
|---|---:|---:|---:|
| 全能力目录 | 57,992 | 7,045 | 84.672 |
| 按需路由 | 58,041 | 8,790 | 94.594 |

本次按需路由没有实际节省Token或时间，不宣称性能提升。默认路由的价值是能力和工具边界清楚、输出契约可检验。两个阶段顺序执行且模型输出有随机性；数字不能推为普遍优劣。原始任务与消耗在`.local/verification/skills-comparison.json`，脚本最终已恢复routed默认策略。
