# Reference evaluation and pipeline timing

The timing harness in `scripts/benchmark_pipeline_http.py` uses authenticated HTTP,
an isolated MySQL schema, RocketMQ, Redis, S3, native media processing, Qdrant and
the actual Agent. Each run owns its services and data directory. Model weights
are shared through a prepared models junction; checkpoints and document vectors
are fresh unless an explicitly labelled reuse probe is requested.

## Timing boundaries

- Upload includes upload-session creation, chunk transfer and merge; loopback is
  not an internet bandwidth benchmark.
- Acceptance ends when the submit API returns. Queue-to-start includes Outbox,
  message delivery, polling and claim/start overhead; it is not pure broker delay.
- `media.download`, `media.parse`, `evidence.index` and `control.complete` are
  separate worker spans. Publication is checked through the user-facing asset
  state and stored spans. Worker return alone does not establish READY.
- First nonempty delivered answer text excludes reset and tool events. It is a
  provisional answer draft, not provider TTFT or a validated final answer.
- Terminal latency is observed by polling and includes that polling uncertainty.
  Cache probes are separate diagnostic requests, not hidden inside a claimed
  ordinary upload-to-answer latency.
- An optional cache ablation preserves then bypasses only this test run's parse
  checkpoints and document-vector rows. Model weights remain warm in the same
  process. It does not move shared models or alter product caching policy.

## Independent reference set

`eval/independent-v1.json` freezes 20 questions before product responses are read.
NASA's *Earth's Water Cycle* is a video-only input; its publisher captions are
reference material and are not uploaded. W3C WAI's *Colors with Good Contrast*
uses the official subtitle file as a text-input control, not an ASR test. Sources
span earth science and accessibility. They are not a representative traffic sample.

Reference claims and time windows are AI-authored from publisher material;
`human_review` remains empty until a person reviews them. Structural validation,
AI semantic assessment and human assessment are separate. Completion, source
name overlap and citation formatting alone do not establish answer correctness.
Course-wide MCP top-six probes are distinct from asset-scoped Agent retrieval;
their time-window hits are not full RAG Recall@K or tool-selection accuracy.

After inspecting first-run answers these cases become regression data, not a
permanently unseen holdout. Additional prompt tuning must use new frozen source
groups for its next independent evaluation. No prompt changes are made merely
to improve this initial baseline.

## Sources and permissions

Checked 2026-11-24:

- [NASA source and publisher captions](https://svs.gsfc.nasa.gov/11054/)
- [NASA media usage guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/)
- [W3C WAI source](https://www.w3.org/WAI/perspective-videos/contrast/)
- [WAI reuse with attribution](https://www.w3.org/WAI/about/using-wai-material/)
- [OpenTelemetry messaging metrics](https://opentelemetry.io/docs/specs/semconv/messaging/messaging-metrics/)
- [LangSmith offline evaluation](https://docs.langchain.com/langsmith/evaluation-types)

Videos, captions, credentials, run ledgers and product outputs remain in the
private verification directory; this document and the reference-question manifest
contain source attribution and evaluation definitions.
