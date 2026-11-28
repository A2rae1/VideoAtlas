// Incremental SSE parser: supports CRLF, chunk boundaries and multiline data.
export class EventStreamParser {
  constructor(receive) {
    this.receive = receive;
    this.buffer = "";
    this.event = { kind: "message", data: [] };
  }
  feed(text) {
    this.buffer += text;
    if (this.buffer.length > 1_000_000) throw new Error("进度消息过大");
    let boundary;
    while ((boundary = this.buffer.indexOf("\n")) >= 0) {
      const line = this.buffer.slice(0, boundary).replace(/\r$/, "");
      this.buffer = this.buffer.slice(boundary + 1);
      if (!line) {
        if (this.event.data.length)
          this.receive({ ...this.event, data: this.event.data.join("\n") });
        this.event = { kind: "message", data: [] };
        continue;
      }
      if (line.startsWith(":")) continue;
      const separator = line.indexOf(":");
      const field = separator < 0 ? line : line.slice(0, separator);
      let value = separator < 0 ? "" : line.slice(separator + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") this.event.kind = value;
      if (field === "data") this.event.data.push(value);
      if (field === "id" && /^\d+$/.test(value)) this.event.id = Number(value);
    }
  }
}

export function safeStoredJson(storage, key) {
  try {
    return JSON.parse(storage.getItem(key) || "null");
  } catch {
    storage.removeItem(key);
    return null;
  }
}

export function isCurrentDraft(job, context, generation) {
  return (
    job.kind === "ASK" &&
    job.course_id === context.course &&
    job.conversation_id === context.chat &&
    generation >= context.generation
  );
}
