import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { digestBlob, openUpload, uploadKey } from "../src/uploads.js";

const metadata = {
  courseId: "c",
  name: "a.srt",
  kind: "SUBTITLE",
  sha256: "a".repeat(64),
  size: 6000000,
  parts: 2,
};
function storage() {
  const values = new Map();
  return {
    getItem: (k) => values.get(k) || null,
    setItem: (k, v) => values.set(k, v),
    removeItem: (k) => values.delete(k),
  };
}

test("multi-block file and part hashing do not alter later whole-file hashes", async () => {
  const bytes = new Uint8Array(6 * 1024 * 1024 + 7).fill(31),
    blob = new Blob([bytes]);
  const expected = createHash("sha256").update(bytes).digest("hex");
  assert.equal(await digestBlob(blob), expected);
  await digestBlob(blob.slice(0, 5 * 1024 * 1024));
  assert.equal(await digestBlob(blob), expected);
});
test("resume reuses server-confirmed first part instead of creating another upload", async () => {
  const store = storage(),
    calls = [];
  store.setItem(uploadKey("u", metadata), "known");
  const result = await openUpload(
    async (path) => {
      calls.push(path);
      return { session: { id: "known" }, parts: [{ part_no: 0 }] };
    },
    store,
    "u",
    metadata,
  );
  assert.equal(result.session.id, "known");
  assert.deepEqual(result.parts, [{ part_no: 0 }]);
  assert.deepEqual(calls, ["/uploads/known"]);
});
test("transient status failure never starts a duplicate upload", async () => {
  const store = storage();
  store.setItem(uploadKey("u", metadata), "known");
  let calls = 0;
  await assert.rejects(
    openUpload(
      async () => {
        calls++;
        throw Object.assign(new Error("offline"), { status: 503 });
      },
      store,
      "u",
      metadata,
    ),
  );
  assert.equal(calls, 1);
  assert.equal(store.getItem(uploadKey("u", metadata)), "known");
});
test("remembered upload identities separate owners, courses and content type", () => {
  assert.notEqual(uploadKey("u", metadata), uploadKey("other", metadata));
  assert.notEqual(
    uploadKey("u", metadata),
    uploadKey("u", { ...metadata, courseId: "other" }),
  );
  assert.notEqual(
    uploadKey("u", metadata),
    uploadKey("u", { ...metadata, kind: "VIDEO" }),
  );
});
