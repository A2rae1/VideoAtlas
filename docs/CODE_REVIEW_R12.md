# Round 12 code review

Base: `ec1fdf281e36f49ca7337a658397f87ab9a661b1`.

Reviewed the production diff, generated web bundle, dependency lock delta, diagnostic scripts and nine new lifecycle cases.

- Recoverable media files are removed both before index publication and on exceptional exit, while the content writer lock is still held. This prevents stale cleanup from deleting a successor generation's files. ASR/OCR checkpoints and the digest-checked complete parse remain available for retry. No recursive directory deletion or object-store source deletion was added.
- Cleanup errors are logged by type without hiding the parser/index exception or retaining the writer lock. A process crash, locked file or old abandoned directory still needs later bounded garbage collection; this change is exit-path cleanup, not a global cache eviction policy.
- FFprobe nonzero exit and invalid JSON become `INVALID_VIDEO`. Missing executables, execution timeouts and lease loss keep their original failure categories. Other media steps retain their own errors; no blanket bad-input conversion hides infrastructure failures.
- The web message is generated into the packaged control resources. No new frontend workflow or framework was added.
- Tile diagnostics use source-bound original SHA and deterministic coordinates, retain every response and alternate method order. They do not publish derived pixels as full-frame production receipts or send expected facts to the model. The negative result is retained; no extra-image production policy was enabled.
- The media benchmark uses a fresh work directory and actual S3, FFmpeg, Whisper and OCR. Lease and preview publishing are explicit local recorders. Its timings exclude index publication and generated notes. Only its own reproducible transient files are removed. `psutil` is a development dependency only; the production dependency versions were not upgraded.
- The long run started with the original diagnostic harness; formatting and additional provenance fields were added afterward. Its execution hash/raw results are preserved, without claiming they match the final harness. A subsequent short-source run includes an exact harness snapshot and compute hashes. Neither run is a controlled speedup comparison.

Validation: Python122; Ruff; web7/build; default control Java33 passed/33 conditional skips. EventFulfill source unchanged: default34 passed/47 conditional skips, plus17 actual tests against its own MySQL test schema. Real malformed-source retry reports `INVALID_VIDEO`, zero model usage and 6MiB→0 local transient bytes; final packaged build was checked again. Six frames were independently redecoded from checksum-matched sources;12 tile hashes/coordinates checked. Twelve paid visual diagnostic calls were recorded; no new product-answer correctness rate is claimed. Installed image code, packaged control JAR and native runtime hashes match.

No blocking finding remains for this limited production change. Visual recognition/selection, ASR quality/speed tradeoffs, persistent cache retention, sustained SSE/ticketing loads and uncertain historical billing reconciliation remain open. Local commit only; runtime/configuration/media/credentials excluded; no remote push.
