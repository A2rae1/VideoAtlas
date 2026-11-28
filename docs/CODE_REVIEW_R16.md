# Round16: bounded SSE writer isolation

Base: `297bb13877a81062172a499167492b2aaa9aacce`.

Real authenticated HTTP reproduces starvation: two clients stop reading with1KiB receive buffers, both shared polling threads block in response writes, and an unrelated stream times out after4.014s. The fix bounds platform writer threads by the existing48-stream admission limit, cancels inactive periodic tasks, and releases a permit only after a blocked physical writer exits. Timeout/error callbacks cannot admit replacement work beyond that bound. Servlet socket errors use the container's error dispatch rather than completing the same response twice. This preserves ownership checks, event cursors, terminal-state-before-page ordering and the300-row page protocol.

The same generated replay fixtures now complete the unrelated352-event stream in0.644s, with final packaged/native build repeating0.645s. Reconnection after the150th event returns exactly202 events without gaps or duplicates. Two new unit scenarios cover blocked-writer isolation and admission retention during timeout. This is a targeted failure test, not high-concurrency capacity or a multi-instance claim. Up to48 admitted platform writers is a deliberate bounded-resource tradeoff; this is not a nonblocking transport conversion.

Python135/Ruff; control Java41 passed/39 conditional skips. Final normal native-worker text ASK regression has2 tasks/8 provider responses and8 source-checked excerpts. Worker production source is unchanged; source/image import, packaged/native/image control JAR hashes match. Web unchanged, no new web-test claim.

Visual experiments remain diagnostics only. A standalone object-first prompt and a shorter single-frame workflow did not consistently fix the arm-sling error; the candidate still invented both hands typing. Its one-call vs two-call reduction is not a quality gain. The candidate and its tests were removed from product code, with exact diagnostic source/report snapshots retained in the workspace audit directory. Twelve observed/cited frame records were checked against the original three W3C source videos; source identity is not semantic correctness. These are developer cases from one publisher/topic family, not a cross-domain blind benchmark.

CPU beam3/beam1 comparison has matching caption WER on three English windows, mixed timing gains, and Chinese90 without human truth. OCR batch16 is slower than6 on four identical Chinese-video frames and changes text. Neither candidate replaces the production beam3/batch6 configuration; no new long-video speedup is claimed.

Round budget208.27702→214.29684/300CNY:43 new reservations,42 settled responses and one unknown sent-request reservation2CNY. That unknown arose when test orchestration restarted the control plane during an active diagnostic; the failure and partial results remain, and the reserve was not refunded. Total ledger1969 plus1128 historical calls; unknown reserves now9CNY. Reasoning text/credentials/runtime media are not committed. No remote push.

No blocking finding remains for the SSE change. Remaining work includes visual recognition/selection across independently labelled domains, quality-preserving media acceleration, cache/orphan and unknown-reservation reconciliation, and longer/multi-instance load. The48 capability matrix and learnerJ1 remain unchanged.

External basis: [Spring Framework6.2 async streaming](https://docs.spring.io/spring-framework/reference/6.2/web/webmvc/mvc-ann-async.html), [DeepSeek vision](https://api-docs.deepseek.com/guides/vision/), [faster-whisper benchmarks](https://github.com/SYSTRAN/faster-whisper), and the locally tested RapidOCR configuration. Detailed reports/snapshots: workspace `项目八股/审查/2026-11-23/第十六轮/`.
