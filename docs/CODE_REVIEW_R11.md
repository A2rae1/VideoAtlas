# Round 11 code review

Baseline: `54cbb0f`. Reviewed the full round diff, the two new Java event-delivery tests, budget fencing, provider pre-send cleanup and the HTTP probe helpers.

- Persistent SSE pages are bounded and shared with the event-query page size. A terminal job drains its remaining events; state is observed before the page read to avoid the completion gap. Existing connection limits remain; blocking-write scalability is not claimed fixed.
- Model reservation locks the task and checks worker, generation, running state and lease before changing the shared budget. Control/worker protocol changes are deployed together. Settlement remains independently idempotent so a proven unsent call can be released after cancellation.
- Only errors before starting the provider client use the new zero-cost cleanup. Post-send/uncertain reservations retain their conservative behavior. Cleanup failure preserves the original fencing error instead of retrying model work.
- The real cancellation probe intercepts the exact window after reservation and prevents construction of a provider client. Test reservations are settled explicitly; unproven historical reserves are not refunded.
- Quota probes require ControlOnly registration and a bindable worker port. An HTTP timeout is not accepted as proof of worker absence. Temporary tasks are cancelled in cleanup.
- The source auditor accepts a new question plan only with explicit `--dataset` hash verification, retaining owner/course/source/revision/quote checks.

Validation: Python113/lint; default Java33 passed with33 conditional skips; separate real-MySQL boundary suite6 passed; real paginated replay, quota/retry, upload/range, cancellation and normal provider-backed ASK. EventFulfill default34 passed/47 skipped with no source changes. Image-installed worker and runtime/control JAR fingerprints match local builds.

No blocking finding remains for this change. Known visual recognition, generic media errors, failed-input retention, sustained-load limits and historical uncertain settlements remain in the workspace backlog. Secrets, runtime data, source videos and dependency caches are excluded from the local commit. No remote push.
