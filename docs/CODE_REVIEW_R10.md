# Round 10 code review

Reviewed locally on 2026-11-20. Baseline import: `160b79a` (previously verified implementation through round 9). The workspace previously had no local Git repository; this import preserves existing source and third-party notices. Private configuration, runtime data, models, test credentials, videos and dependency caches are excluded.

## Scope and findings

- Reviewed the full round diff and new test/audit helpers. Source access remains constrained to the authenticated task manifest, owner, asset, revision, source hash and timestamp. Cache hits do not bypass current-job receipt registration or Java's lease/version validation.
- Fixed unnecessary global recovery for single-moment questions and prevented transcript/OCR citations from grounding a pixel-only answer. Mixed audio/visual requests retain their existing capabilities.
- Fixed redundant full-video downloads for verified cached frames. Cached bytes and metadata must agree; invalid records re-decode from the authorized original. A source video is not retained as another permanent multi-GB copy.
- Found and fixed malformed citation entries raising an unhandled attribute error before normal answer validation. The regression proves the answer enters the repair path instead of crashing the job.
- The initial benchmark used a coarse Windows monotonic clock. Repeated the same comparison with `perf_counter`; the first zero-duration reading is not interpreted as zero latency. Receipt registration is a declared test double in that component comparison.
- Verification script owner checks and source decoding were reviewed before execution. Expected facts are not included in model requests. New-source tests remain distinct from the old development cases.

## Validation and disposition

109 Python tests and full Python lint passed. Real S3/FFmpeg comparison and real ASK cases are recorded in the workspace round-10 evidence. Final worker installed code is checked against the rebuilt image. Java and browser code did not change, so their suites were not repeated. No blocking finding remains for this change.

Known limitations remain explicit: sling/limb recognition, automatic frame selection, generated-detail accuracy, cache retention/garbage collection, and long-video resource contention. They are not claimed solved by a code review or by citation integrity. Only a local Git commit is authorized by this round; no remote publish is performed.
