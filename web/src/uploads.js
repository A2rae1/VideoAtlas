import { createSHA256 } from "hash-wasm";

export async function digestBlob(blob, progress = () => {}, signal) {
  const hash = await createSHA256();
  hash.init();
  for (let start = 0; start < blob.size; start += 4 * 1024 * 1024) {
    signal?.throwIfAborted();
    hash.update(
      new Uint8Array(
        await blob.slice(start, start + 4 * 1024 * 1024).arrayBuffer(),
      ),
    );
    progress(Math.min(blob.size, start + 4 * 1024 * 1024) / blob.size);
  }
  return hash.digest("hex");
}

export function uploadKey(owner, metadata) {
  return [
    "atlas-upload-v2",
    owner,
    metadata.courseId,
    metadata.kind,
    metadata.sha256,
    metadata.name,
  ]
    .map(encodeURIComponent)
    .join(":");
}

export async function openUpload(api, storage, owner, metadata) {
  const key = uploadKey(owner, metadata),
    id = storage.getItem(key);
  if (id) {
    try {
      const status = await api("/uploads/" + encodeURIComponent(id));
      return { key, ...status };
    } catch (error) {
      if (error.status !== 404) throw error;
      storage.removeItem(key);
    }
  }
  const created = await api("/uploads", { method: "POST", body: metadata });
  storage.setItem(key, created.id);
  return { key, session: { id: created.id }, parts: [] };
}
