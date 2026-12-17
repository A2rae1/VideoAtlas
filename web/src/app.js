import { digestBlob, openUpload } from "./uploads.js";
import { marked } from "marked";
import DOMPurify from "dompurify";
import { EventStreamParser, safeStoredJson, isCurrentDraft } from "./stream.js";

const $ = (id) => document.getElementById(id);
const state = {
  token: localStorage.getItem("atlas-token"),
  user: safeStoredJson(localStorage, "atlas-user"),
  course: null,
  assets: [],
  chats: [],
  chat: null,
  tab: "assets",
  streams: new Map(),
  generations: new Map(),
  file: null,
  upload: null,
};
const stateNames = {
  UPLOADING: "上传中",
  UPLOADED: "待解析",
  READY: "已就绪",
  QUEUED: "等待受理",
  RUNNING: "处理中",
  SUCCEEDED: "已完成",
  FAILED: "未完成",
  CANCELLED: "已取消",
};
const jobNames = {
  INGEST: "资料解析",
  ANALYZE: "学习资料",
  ASK: "学习答疑",
  GRADE: "自测反馈",
};
let register = false,
  noticeTimer,
  pollTimer,
  viewerGeneration = 0;
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
function notice(message) {
  $("notice").textContent = message;
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => ($("notice").hidden = true), 4500);
}
function markdown(text) {
  const node = el("div", "markdown");
  node.innerHTML = DOMPurify.sanitize(marked.parse(String(text || "")), {
    FORBID_TAGS: ["img", "iframe", "style", "script"],
    FORBID_ATTR: ["style"],
  });
  return node;
}
async function api(path, options = {}) {
  const headers = {
    Authorization: "Bearer " + state.token,
    ...options.headers,
  };
  if (
    options.body &&
    typeof options.body !== "string" &&
    !(options.body instanceof Blob)
  ) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.body);
  }
  const response = await fetch("/api" + path, { ...options, headers });
  if (!response.ok) {
    let message = "请求未完成";
    try {
      message = (await response.json()).error || message;
    } catch {}
    if (response.status === 401) {
      logout();
      message = "登录已过期，请重新登录";
    }
    throw Object.assign(new Error(message), { status: response.status });
  }
  return response.status === 204 ||
    !response.headers.get("content-type")?.includes("json")
    ? null
    : response.json();
}
function button(text, action, primary = false) {
  const node = el("button", primary ? "primary" : "subtle", text);
  node.type = "button";
  node.onclick = () =>
    Promise.resolve(action()).catch((error) => notice(error.message));
  return node;
}
async function busy(node, action) {
  node.disabled = true;
  try {
    return await action();
  } catch (error) {
    notice(error.message);
    throw error;
  } finally {
    node.disabled = false;
  }
}
function logout() {
  viewerGeneration++;
  $("video").pause();
  state.uploadController?.abort();
  Object.assign(state, {
    user: null,
    course: null,
    chat: null,
    assets: [],
    chats: [],
    file: null,
    upload: null,
  });
  $("upload-progress").hidden = true;
  for (const controller of state.streams.values()) controller.abort();
  state.streams.clear();
  clearInterval(pollTimer);
  state.token = null;
  localStorage.removeItem("atlas-token");
  localStorage.removeItem("atlas-user");
  $("workspace").hidden = true;
  $("auth").hidden = false;
}
async function promptText(title, value = "", limit = 160, readOnly = false) {
  const dialog = $("text-dialog");
  $("dialog-title").textContent = title;
  $("dialog-value").value = value;
  $("dialog-value").readOnly = readOnly;
  $("dialog-value").maxLength = limit;
  $("dialog-value").rows = limit > 160 ? 12 : 2;
  dialog.returnValue = "";
  dialog.showModal();
  $("dialog-value").focus();
  return new Promise((resolve) =>
    dialog.addEventListener(
      "close",
      () =>
        resolve(
          dialog.returnValue === "ok" ? $("dialog-value").value.trim() : null,
        ),
      { once: true },
    ),
  );
}
async function enter() {
  if (!state.token) return;
  state.user = await api("/me");
  localStorage.setItem("atlas-user", JSON.stringify(state.user));
  $("auth").hidden = true;
  $("workspace").hidden = false;
  $("user-name").textContent = state.user?.email || "";
  await loadCourses();
  await loadBudget();
  clearInterval(pollTimer);
  pollTimer = setInterval(() => {
    if (state.course) refreshJobs().catch(() => {});
  }, 3500);
}
async function loadBudget() {
  const data = await api("/budget");
  $("budget").textContent =
    `模型费用上界 ¥${Number(data.upper_cny).toFixed(2)} / ¥${data.cap_cny}`;
}
async function loadCourses() {
  const token = state.token;
  const courses = await api("/courses");
  if (state.token !== token) return;
  $("course-list").replaceChildren();
  for (const course of courses) {
    const node = button(course.title, () => selectCourse(course));
    if (state.course?.id === course.id) node.classList.add("active");
    $("course-list").append(node);
  }
  if (!state.course && courses.length) await selectCourse(courses[0]);
}
async function newCourse() {
  const title = await promptText("新建课程或专题");
  if (!title) return;
  state.courseLoading = true;
  $("upload-button").disabled = true;
  try {
    const course = await api("/courses", { method: "POST", body: { title } });
    await selectCourse(course);
    await loadCourses();
  } finally {
    state.courseLoading = false;
    $("upload-button").disabled = !!state.uploadBusy;
  }
}
async function selectCourse(course) {
  viewerGeneration++;
  $("video").pause();
  $("chat-draft").hidden = true;
  state.course = course;
  state.chat = null;
  $("course-title").textContent = course.title;
  $("course-subtitle").textContent =
    "整理视频与课件，让知识有依据，疑问有回应。";
  $("empty").hidden = true;
  $("course-content").hidden = false;
  $("upload-button").hidden = false;
  $("viewer").hidden = true;
  await Promise.all([
    loadAssets(),
    loadChats(),
    loadArtifacts(),
    refreshJobs(),
  ]);
  if (state.course?.id !== course.id) return;
  document
    .querySelectorAll("nav button")
    .forEach((node) =>
      node.classList.toggle("active", node.textContent === course.title),
    );
}
function switchTab(tab) {
  state.tab = tab;
  document
    .querySelectorAll("[data-tab]")
    .forEach((node) =>
      node.classList.toggle("active", node.dataset.tab === tab),
    );
  for (const name of ["assets", "notes", "chat", "jobs"])
    $("tab-" + name).hidden = name !== tab;
}
function selectOptions(node, assets, label) {
  const previous = node.value;
  node.replaceChildren(new Option(label, ""));
  for (const asset of assets.filter((a) => a.published_revision != null))
    node.add(new Option(asset.name, asset.id));
  if ([...node.options].some((o) => o.value === previous))
    node.value = previous;
}
async function loadAssets() {
  if (!state.course) return;
  const courseId = state.course.id;
  const assets = await api("/courses/" + courseId + "/assets");
  if (state.course?.id !== courseId) return;
  state.assets = assets;
  $("asset-list").replaceChildren();
  for (const asset of state.assets) {
    const card = el("div", "asset-card");
    card.append(el("h3", "", asset.name));
    const meta = el("div", "meta");
    meta.append(
      el(
        "span",
        "badge " + (asset.state === "READY" ? "ready" : ""),
        stateNames[asset.state] || asset.state,
      ),
      document.createTextNode(
        ` · ${asset.kind === "VIDEO" ? "视频" : asset.kind === "PDF" ? "课件" : "字幕"} · 版本 ${asset.published_revision ?? asset.revision}`,
      ),
    );
    card.append(meta);
    const actions = el("div", "actions");
    if (asset.object_key)
      actions.append(button("查看资料", () => viewAsset(asset)));
    if (["UPLOADED", "READY"].includes(asset.state))
      actions.append(
        button(
          asset.state === "READY" ? "重新解析" : "解析资料",
          () => processAsset(asset),
          asset.state === "UPLOADED",
        ),
      );
    card.append(actions);
    $("asset-list").append(card);
  }
  if (!state.assets.length)
    $("asset-list").append(
      el("p", "muted", "这里还没有资料，上传一个视频或课件开始吧。"),
    );
  selectOptions($("analysis-scope"), state.assets, "整门课程");
  selectOptions($("chat-scope"), state.assets, "整门课程");
}
const digest = (blob, progress) =>
  digestBlob(blob, progress, state.uploadController?.signal);
async function upload(file, courseId = state.course?.id) {
  if (state.uploadBusy) throw new Error("已有文件正在上传，请稍候");
  if (state.courseLoading) throw new Error("课程正在准备，请稍候再上传");
  if (!file || !courseId) throw new Error("请先选择课程和文件");
  state.uploadBusy = true;
  state.uploadController = new AbortController();
  $("upload-button").disabled = true;
  try {
    state.file = file;
    state.uploadCourseId = courseId;
    $("upload-progress").hidden = false;
    $("upload-resume").hidden = true;
    $("upload-label").textContent = "校验文件…";
    const hash = await digest(file, (p) => ($("upload-bar").value = p * 15));
    const kind = /\.pdf$/i.test(file.name)
      ? "PDF"
      : /\.(srt|vtt)$/i.test(file.name)
        ? "SUBTITLE"
        : "VIDEO";
    const request = (path, options = {}) =>
      api(path, { ...options, signal: state.uploadController.signal });
    const status = await openUpload(request, localStorage, state.user.id, {
      courseId,
      name: file.name,
      kind,
      size: file.size,
      parts: Math.ceil(file.size / (5 * 1024 * 1024)),
      sha256: hash,
    });
    const session = status.session;
    state.upload = session.id;
    const done = new Set(status.parts.map((p) => p.part_no));
    const total = Math.ceil(file.size / (5 * 1024 * 1024));
    for (let part = 0; part < total; part++) {
      if (!done.has(part)) {
        const blob = file.slice(
          part * 5 * 1024 * 1024,
          Math.min(file.size, (part + 1) * 5 * 1024 * 1024),
        );
        await request(`/uploads/${session.id}/parts/${part}`, {
          method: "PUT",
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Content-SHA256": await digest(blob),
          },
          body: blob,
        });
      }
      $("upload-label").textContent = `上传资料 ${part + 1}/${total}`;
      $("upload-bar").value = 15 + ((part + 1) / total) * 80;
    }
    $("upload-label").textContent = "合并与校验文件…";
    const asset = await request("/uploads/" + session.id + "/complete", {
      method: "POST",
    });
    localStorage.removeItem(status.key);
    $("upload-bar").value = 100;
    $("upload-label").textContent = "上传完成，正在准备解析";
    await loadAssets();
    await processAsset(asset);
    setTimeout(() => ($("upload-progress").hidden = true), 1500);
  } finally {
    state.uploadBusy = false;
    $("upload-button").disabled = false;
  }
}
async function processAsset(asset) {
  const job = await api(`/assets/${asset.id}/process`, {
    method: "POST",
    headers: { "Idempotency-Key": crypto.randomUUID() },
  });
  watch(job);
  notice("解析已受理，可以继续使用工作台");
  await refreshJobs();
}
async function viewAsset(
  asset,
  time = 0,
  page = null,
  revision = asset.published_revision ?? asset.revision,
) {
  const request = ++viewerGeneration;
  $("spans").replaceChildren();
  const media = $("video");
  media.pause();
  media.onloadedmetadata = media.ontimeupdate = media.onerror = null;
  media.removeAttribute("src");
  media.load();
  $("viewer").hidden = false;
  $("viewer-title").textContent =
    asset.name + (revision !== (asset.published_revision ?? asset.revision) ? ` · 历史版本 ${revision}` : "");
  $("video").hidden = asset.kind !== "VIDEO";
  $("pdf-viewer").hidden = asset.kind !== "PDF";
  const playback = await api(`/assets/${asset.id}/playback`, {
    method: "POST",
  });
  if (request !== viewerGeneration) return;
  if (asset.kind === "VIDEO") {
    const video = $("video");
    video.src = playback.url;
    video.onloadedmetadata = () => {
      video.currentTime = time;
    };
    let renewedAt = Date.now(),
      renewing = false;
    const renew = async () => {
      if (renewing || Date.now() - renewedAt < 12 * 60 * 1000) return;
      renewing = true;
      try {
        const next = await api(`/assets/${asset.id}/playback`, {
          method: "POST",
        });
        if (
          request !== viewerGeneration ||
          video.src !== new URL(playback.url, location.origin).href
        )
          return;
        const position = video.currentTime,
          playing = !video.paused;
        playback.url = next.url;
        video.onloadedmetadata = () => {
          video.currentTime = position;
          if (playing) video.play().catch(() => {});
        };
        video.src = next.url;
        renewedAt = Date.now();
      } catch (error) {
        notice(error.message);
      } finally {
        renewing = false;
      }
    };
    video.ontimeupdate = renew;
    video.onerror = renew;
  } else if (asset.kind === "PDF")
    $("pdf-viewer").src = playback.url + (page ? "#page=" + page : "");
  $("spans").replaceChildren();
  {
    const published = asset.published_revision != null && revision <= asset.published_revision;
    const spans = published
      ? await api(`/assets/${asset.id}/spans?revision=${revision}`)
      : (await api(`/assets/${asset.id}/preview`)).spans;
    if (request !== viewerGeneration) return;
    if (!published) {
      $("spans").append(el("p", "muted", "解析中的片段预览，尚未覆盖完整资料；完成后可生成学习资料并问答。"));
      if (asset.kind === "VIDEO") {
        const form = el("form", "actions");
        const input = el("input");
        input.placeholder = "搜索已识别的语音";
        input.setAttribute("aria-label", input.placeholder);
        input.maxLength = 120;
        input.required = true;
        const submit = el("button", "", "搜索");
        const results = el("div");
        form.append(input, submit);
        $("spans").append(form, results);
        form.addEventListener("submit", async (event) => {
          event.preventDefault();
          const query = input.value.trim();
          if (!query) return;
          submit.disabled = true;
          try {
            const response = await api(
              `/assets/${asset.id}/preview/search?q=${encodeURIComponent(query)}`,
            );
            if (request !== viewerGeneration) return;
            results.replaceChildren();
            if (response.coverage === "partial_transcript")
              results.append(el("p", "muted", `语音片段已识别至 ${formatTime(response.covered_until_ms)}，搜索范围随解析更新。`));
            if (!response.spans.length)
              results.append(el("p", "muted", "当前可搜索范围内没有匹配片段。"));
            for (const span of response.spans) {
              const line = el("div", "span-row");
              line.append(button(formatTime(span.start_ms), () => {
                media.currentTime = span.start_ms / 1000;
              }), el("div", "span-text", span.text_body));
              results.append(line);
            }
          } catch (error) {
            if (request === viewerGeneration) notice(error.message);
          } finally {
            submit.disabled = false;
          }
        });
      }
    }
    for (const span of spans) {
      const row = el("div", "span-row");
      const jump = button(
        span.page_no ? "第" + span.page_no + "页" : formatTime(span.start_ms),
        async () => {
          if (asset.kind === "VIDEO")
            $("video").currentTime = span.start_ms / 1000;
          else if (asset.kind === "PDF")
            $("pdf-viewer").src = playback.url + "#page=" + span.page_no;
        },
      );
      jump.className = "time";
      row.append(jump, el("div", "span-text", span.text_body));
      const edit = button("纠正", async () => {
        const text = await promptText("纠正片段文字", span.text_body, 3000);
        if (!text || text === span.text_body) return;
        const job = await api(`/assets/${asset.id}/corrections`, {
          method: "POST",
          body: { revision: asset.revision, spanId: span.span_id, text },
        });
        watch(job);
        notice("已保存修订，正在更新索引");
        await loadAssets();
      });
      edit.className = "edit";
      if (revision === asset.revision && asset.state === "READY")
        row.append(edit);
      $("spans").append(row);
    }
  }
  $("viewer").scrollIntoView({ behavior: "smooth", block: "start" });
}
function formatTime(ms) {
  const value = Math.floor(ms / 1000);
  return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, "0")}`;
}
function citations(items) {
  const row = el("div", "citations");
  for (let i = 0; i < items.length; i++) {
    const cite = items[i],
      asset = state.assets.find((a) => a.id === cite.asset_id);
    const label = `[${i + 1}] ${cite.asset_name} · ${cite.page ? "第" + cite.page + "页" : formatTime(cite.start_ms || 0)}${asset && asset.published_revision !== cite.revision ? " · 旧版本" : ""}`;
    const node = button(label, async () => {
      if (!asset) throw new Error("该来源当前不可用");
      if (cite.source === "VISUAL") {
        const response = await fetch(`/api/frames/${encodeURIComponent(cite.frame_id)}`, {
          headers: { Authorization: "Bearer " + state.token },
        });
        if (!response.ok) throw new Error("画面证据当前不可用，请刷新登录后重试");
        const url = URL.createObjectURL(await response.blob());
        const dialog = el("dialog", "visual-evidence");
        const image = el("img");
        image.src = url;
        image.alt = `${cite.asset_name} ${formatTime(cite.start_ms)}的原始画面`;
        image.style.maxWidth = "min(90vw, 1280px)";
        image.style.maxHeight = "75vh";
        dialog.append(el("p", "", label + " · 画面证据（非讲者原文）"), image,
          button("返回视频", async () => {
            dialog.close();
            switchTab("assets");
            await viewAsset(asset, (cite.start_ms || 0) / 1000, null, cite.revision);
          }), button("关闭", () => dialog.close()));
        dialog.addEventListener("close", () => { URL.revokeObjectURL(url); dialog.remove(); }, { once: true });
        document.body.append(dialog);
        dialog.showModal();
        return;
      }
      switchTab("assets");
      await viewAsset(
        asset,
        (cite.start_ms || 0) / 1000,
        cite.page,
        cite.revision,
      );
    });
    node.className = "citation";
    node.title = cite.source === "VISUAL" ? "查看原始画面（非讲者原文）" : cite.quote;
    row.append(node);
  }
  return row;
}
async function loadChats() {
  if (!state.course) return;
  const courseId = state.course.id;
  const chats = await api(`/courses/${courseId}/conversations`);
  if (state.course?.id !== courseId) return;
  state.chats = chats;
  $("chat-select").replaceChildren(new Option("选择已有会话", ""));
  for (const chat of state.chats)
    $("chat-select").add(new Option(chat.title, chat.id));
  if (state.chat) $("chat-select").value = state.chat.id;
  else if (state.chats.length) {
    state.chat = state.chats[0];
    $("chat-select").value = state.chat.id;
  }
  await loadMessages();
}
async function newChat() {
  const title = await promptText("新建答疑会话", "学习答疑");
  if (!title) return;
  state.chat = await api(`/courses/${state.course.id}/conversations`, {
    method: "POST",
    body: { title, assetId: $("chat-scope").value || null },
  });
  await loadChats();
  switchTab("chat");
}
async function loadMessages() {
  const box = $("messages");
  box.replaceChildren();
  if (!state.chat) {
    box.append(el("div", "chat-empty", "新建一个答疑会话，开始向课程提问。"));
    return;
  }
  const chatId = state.chat.id;
  const messages = await api(`/conversations/${chatId}/messages`);
  if (state.chat?.id !== chatId) return;
  for (const message of messages) {
    const node = el("div", "message " + message.role);
    node.append(
      el("div", "meta", message.role === "user" ? "你" : "VideoAtlas"),
      markdown(message.body),
    );
    const refs = JSON.parse(message.citations || "[]");
    if (refs.length) node.append(citations(refs));
    box.append(node);
  }
  box.scrollTop = box.scrollHeight;
}
async function loadArtifacts() {
  if (!state.course) return;
  const courseId = state.course.id;
  const items = await api(`/courses/${courseId}/artifacts`);
  if (state.course?.id !== courseId) return;
  $("artifact-list").replaceChildren();
  for (const item of items) {
    const body = JSON.parse(item.body);
    const card = el("article", "artifact-card");
    card.append(
      el("h3", "", item.title),
      el("p", "meta", `${item.kind} · 笔记版本 ${item.revision}`),
      markdown(body.markdown || body.answer || ""),
    );
    if (body.citations?.length) card.append(citations(body.citations));
    for (const question of body.questions || []) {
      const quiz = el("section", "quiz-question");
      quiz.append(el("h4", "", question.question));
      const answer = el("details");
      answer.append(el("summary", "", "参考解析"), markdown(question.answer));
      quiz.append(answer);
      card.append(quiz);
    }
    if (body.coverage)
      card.append(
        el(
          "p",
          "meta",
          `已整理 ${body.coverage.batches_completed}/${body.coverage.batches_total} 个资料批次 · ${body.coverage.source_spans} 条原始证据`,
        ),
      );
    for (const chapter of body.chapters || []) {
      const details = el("details", "chapter-sources");
      details.append(el("summary", "", chapter.title + " · 查看来源"));
      details.append(citations(chapter.citations || []));
      card.append(details);
    }
    const actions = el("div", "actions");
    actions.append(
      button("导出 Markdown", async () => {
        const response = await fetch(`/api/artifacts/${item.id}/export`, {
          headers: { Authorization: "Bearer " + state.token },
        });
        if (!response.ok) throw new Error("导出失败");
        const url = URL.createObjectURL(await response.blob());
        const a = el("a");
        a.href = url;
        a.download = item.title + ".md";
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }),
    );
    actions.append(
      button("编辑笔记", async () => {
        const raw = await promptText(
          "编辑Markdown内容",
          body.markdown || body.answer || "",
          100000,
        );
        if (raw === null) return;
        await api(`/artifacts/${item.id}`, {
          method: "PUT",
          body: { revision: item.revision, markdown: raw },
        });
        await loadArtifacts();
      }),
    );
    actions.append(
      button("版本历史", async () => {
        const versions = await api(`/artifacts/${item.id}/revisions`);
        const text = versions
          .map(
            (version) =>
              `版本 ${version.revision}\n${JSON.parse(version.body).markdown || ""}`,
          )
          .join("\n\n────────\n\n");
        await promptText("笔记版本历史", text, 100000, true);
      }),
    );
    card.append(actions);
    $("artifact-list").append(card);
  }
}
async function refreshJobs() {
  if (!state.course) return;
  const courseId = state.course.id;
  const jobs = await api(`/courses/${courseId}/jobs`);
  if (state.course?.id !== courseId) return;
  $("job-list").replaceChildren();
  for (const job of jobs) {
    const card = el("div", "job-card");
    const row = el("div", "row");
    row.append(
      el("h3", "", jobNames[job.kind] || job.kind),
      el("span", "badge", stateNames[job.state] || job.state),
    );
    card.append(row);
    const progress = el("progress");
    progress.max = 100;
    progress.value = job.progress;
    card.append(
      progress,
      el("p", "meta", job.stage || stateNames[job.state] || job.state),
    );
    if (job.error_code)
      card.append(el("p", "job-error", job.error_code === "NO_VIDEO_STREAM" ? "文件只有音轨，请上传包含画面的视频" : job.error_code === "INVALID_VIDEO" ? "无法读取视频，请检查文件是否完整、格式是否受支持" : job.error_code === "NO_ANALYSIS_EVIDENCE" ? "没有可整理的语音或文字；视频可在问答中指定时间查看画面" : "任务未完成：" + job.error_code));
    const actions = el("div", "actions");
    if (["QUEUED", "READY", "RUNNING"].includes(job.state)) {
      watch(job);
      actions.append(
        button("取消任务", async () => {
          await api(`/jobs/${job.id}/cancel`, { method: "POST" });
          await refreshJobs();
        }),
      );
    }
    if (["FAILED", "CANCELLED"].includes(job.state))
      actions.append(
        button("重试", async () => {
          const retried = await api(`/jobs/${job.id}/retry`, {
            method: "POST",
          });
          watch(retried);
          await refreshJobs();
        }),
      );
    card.append(actions);
    $("job-list").append(card);
  }
}
async function watch(job) {
  state.generations.set(
    job.id,
    Math.max(job.generation || 1, state.generations.get(job.id) || 1),
  );
  if (state.streams.has(job.id)) return;
  const controller = new AbortController();
  state.streams.set(job.id, controller);
  try {
    let cursor = 0;
    for (let attempt = 0; attempt < 50; attempt++) {
      const response = await fetch(
        `/api/jobs/${job.id}/events?after=${cursor}`,
        {
          headers: { Authorization: "Bearer " + state.token },
          signal: controller.signal,
        },
      );
      if (!response.ok) break;
      const reader = response.body.getReader(),
        decoder = new TextDecoder();
      const parser = new EventStreamParser((event) => {
        if (event.id) cursor = event.id;
        const token = JSON.parse(event.data);
        const generation = token.generation || 1;
        const currentGeneration = state.generations.get(job.id) || 1;
        if (
          event.kind === "token" &&
          isCurrentDraft(
            job,
            {
              course: state.course?.id,
              chat: state.chat?.id,
              generation: currentGeneration,
            },
            generation,
          )
        ) {
          state.generations.set(job.id, generation);
          $("chat-draft").hidden = false;
          if (token.reset) $("chat-draft").lastElementChild.textContent = "";
          $("chat-draft").lastElementChild.textContent += token.text || "";
        }
      });
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        parser.feed(decoder.decode(value, { stream: true }));
      }
      const current = await api(`/jobs/${job.id}`);
      if (["SUCCEEDED", "FAILED", "CANCELLED"].includes(current.state)) {
        if (job.kind === "ASK") $("chat-draft").hidden = true;
        await Promise.all([
          loadAssets(),
          loadMessages(),
          loadArtifacts(),
          loadBudget(),
        ]);
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 800));
    }
  } catch (error) {
    if (error.name !== "AbortError") console.debug("进度连接稍后重连");
  } finally {
    state.streams.delete(job.id);
  }
}
$("auth-switch").onclick = () => {
  register = !register;
  $("auth-title").textContent = register ? "创建你的学习空间" : "欢迎回来";
  $("auth-submit").textContent = register ? "注册并进入" : "登录";
  $("auth-switch").textContent = register
    ? "已有账号？登录"
    : "还没有账号？注册";
};
$("auth-form").onsubmit = (event) => {
  event.preventDefault();
  $("auth-error").textContent = "";
  busy($("auth-submit"), async () => {
    try {
      const response = await fetch(
        "/api/auth/" + (register ? "register" : "login"),
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            email: $("email").value,
            password: $("password").value,
          }),
        },
      );
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "登录未完成");
      state.token = result.token;
      state.user = result.user;
      localStorage.setItem("atlas-token", state.token);
      localStorage.setItem("atlas-user", JSON.stringify(state.user));
      await enter();
    } catch (error) {
      $("auth-error").textContent = error.message;
    }
  }).catch(() => {});
};
$("logout").onclick = logout;
$("add-course").onclick = () => newCourse().catch((e) => notice(e.message));
$("empty-create").onclick = $("add-course").onclick;
$("upload-button").onclick = () => $("file-input").click();
$("file-input").onchange = () => {
  const file = $("file-input").files[0];
  $("file-input").value = "";
  if (!file) return;
  upload(file).catch((error) => {
    if (error.name === "AbortError" || !state.token) return;
    notice(error.message);
    $("upload-label").textContent = "上传中断，可以继续";
    $("upload-resume").hidden = false;
  });
};
$("upload-resume").onclick = () =>
  upload(state.file, state.uploadCourseId).catch((e) => notice(e.message));
$("viewer-close").onclick = () => {
  $("viewer").hidden = true;
  $("video").pause();
};
document
  .querySelectorAll("[data-tab]")
  .forEach((node) => (node.onclick = () => switchTab(node.dataset.tab)));
$("chat-select").onchange = () => {
  $("chat-draft").hidden = true;
  state.chat = state.chats.find((c) => c.id === $("chat-select").value) || null;
  loadMessages().catch((e) => notice(e.message));
};
$("new-chat").onclick = () => newChat().catch((e) => notice(e.message));
$("analyze").onclick = () =>
  busy($("analyze"), async () => {
    const job = await api(`/courses/${state.course.id}/analysis`, {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: {
        goal: $("analysis-goal").value || "梳理主要概念、结论、重点和易错点",
        mode: $("analysis-mode").value,
        assetId: $("analysis-scope").value || null,
      },
    });
    watch(job);
    notice("学习资料正在整理");
    switchTab("jobs");
    await refreshJobs();
  }).catch(() => {});
$("ask-form").onsubmit = (event) => {
  event.preventDefault();
  busy($("ask"), async () => {
    if (!state.chat) {
      state.chat = await api(`/courses/${state.course.id}/conversations`, {
        method: "POST",
        body: {
          title: $("question").value.slice(0, 30),
          assetId: $("chat-scope").value || null,
        },
      });
      await loadChats();
    }
    const job = await api(`/conversations/${state.chat.id}/messages`, {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: { question: $("question").value },
    });
    $("question").value = "";
    watch(job);
    await loadMessages();
  }).catch(() => {});
};
enter().catch((error) => {
  notice(error.message);
  if (!state.token) logout();
});
