import test from "node:test";
import assert from "node:assert/strict";
import {
  EventStreamParser,
  safeStoredJson,
  isCurrentDraft,
} from "../src/stream.js";

test("SSE CRLF and multiline data survive every possible chunk boundary", () => {
  const input =
    ':keepalive\r\nid: 12\r\nevent: token\r\ndata: {"text":\r\ndata: "中文"}\r\n\r\n';
  for (let i = 0; i < input.length; i++) {
    const events = [];
    const parser = new EventStreamParser((event) => events.push(event));
    parser.feed(input.slice(0, i));
    parser.feed(input.slice(i));
    assert.deepEqual(events, [
      { id: 12, kind: "token", data: '{"text":\n"中文"}' },
    ]);
  }
});
test("malformed local state cannot prevent application startup", () => {
  let removed = false;
  assert.equal(
    safeStoredJson(
      { getItem: () => "{broken", removeItem: () => (removed = true) },
      "user",
    ),
    null,
  );
  assert.equal(removed, true);
});
test("draft tokens stay in the selected course, chat and generation", () => {
  const job = { kind: "ASK", course_id: "c", conversation_id: "a" };
  assert.equal(
    isCurrentDraft(job, { course: "c", chat: "a", generation: 4 }, 4),
    true,
  );
  assert.equal(
    isCurrentDraft(job, { course: "c", chat: "b", generation: 4 }, 4),
    false,
  );
  assert.equal(
    isCurrentDraft(job, { course: "other", chat: "a", generation: 4 }, 4),
    false,
  );
  assert.equal(
    isCurrentDraft(job, { course: "c", chat: "a", generation: 4 }, 3),
    false,
  );
});
