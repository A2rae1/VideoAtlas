package cn.hm.videoatlas;

import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.*;
import org.springframework.http.*;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

@RestController
@RequestMapping("/api")
public class LibraryController {
  private final LibraryService library;
  private final UploadService uploads;
  private final JobService jobs;
  private final ArtifactService artifacts;
  private final Admission admission;
  private final BudgetService budget;
  private final JobEvents events;
  private final Support codec;
  private final MaterialRevisionService revisions;
  private final EvidencePreviewService previews;

  public LibraryController(
      LibraryService library,
      UploadService uploads,
      JobService jobs,
      ArtifactService artifacts,
      Admission admission,
      BudgetService budget,
      JobEvents events,
      Support codec, MaterialRevisionService revisions, EvidencePreviewService previews) {
    this.library = library;
    this.uploads = uploads;
    this.jobs = jobs;
    this.artifacts = artifacts;
    this.admission = admission;
    this.budget = budget;
    this.events = events;
    this.codec = codec;
    this.revisions = revisions;
    this.previews = previews;
  }

  @GetMapping("/courses")
  public Object courses(@AuthenticationPrincipal Jwt jwt) {
    return library.courses(jwt.getSubject());
  }

  @GetMapping("/me")
  public Object me(@AuthenticationPrincipal Jwt jwt) {
    return Map.of("id", jwt.getSubject(), "email", jwt.getClaimAsString("email"));
  }

  @PostMapping("/courses")
  public Object course(@AuthenticationPrincipal Jwt jwt, @RequestBody Map<String, String> body) {
    return library.createCourse(jwt.getSubject(), body.get("title"));
  }

  @GetMapping("/courses/{id}/assets")
  public Object assets(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return library.assets(jwt.getSubject(), id);
  }

  @PostMapping("/uploads")
  public Object upload(@AuthenticationPrincipal Jwt jwt, @RequestBody UploadService.Request body) {
    return uploads.create(jwt.getSubject(), body);
  }

  @GetMapping("/uploads/{id}")
  public Object uploadStatus(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return uploads.status(jwt.getSubject(), id);
  }

  @PutMapping("/uploads/{id}/parts/{part}")
  public void part(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @PathVariable int part,
      @RequestHeader("X-Content-SHA256") String hash,
      HttpServletRequest req)
      throws IOException {
    uploads.part(
        jwt.getSubject(), id, part, hash, req.getInputStream(), req.getContentLengthLong());
  }

  @PostMapping("/uploads/{id}/complete")
  public Object complete(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    uploads.session(jwt.getSubject(), id);
    return uploads.complete(jwt.getSubject(), id);
  }

  @PostMapping("/assets/{id}/process")
  public Object process(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestHeader("Idempotency-Key") String key) {
    admission.check(jwt.getSubject());
    var asset = library.asset(jwt.getSubject(), id);
    return jobs.submit(
        jwt.getSubject(), (String) asset.get("course_id"), id, null, "INGEST", Map.of(), key);
  }

  @GetMapping("/assets/{id}/spans")
  public Object spans(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestParam(required = false) Integer revision) {
    return library.spans(jwt.getSubject(), id, revision);
  }

  @GetMapping("/assets/{id}/preview")
  public Object preview(@AuthenticationPrincipal Jwt jwt,@PathVariable String id) {
    return previews.get(jwt.getSubject(),id);
  }

  @GetMapping("/assets/{id}/preview/search")
  public Object searchPreview(@AuthenticationPrincipal Jwt jwt, @PathVariable String id,
      @RequestParam String q) {
    return previews.search(jwt.getSubject(),id,q);
  }

  @PostMapping("/assets/{id}/corrections")
  public Object correct(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestBody Map<String, Object> body) {
    return revisions.correct(
            jwt.getSubject(),
            id,
            ((Number) body.get("revision")).intValue(),
            (String) body.get("spanId"),
            (String) body.get("text"));
  }

  @PostMapping("/courses/{id}/analysis")
  public Object analyze(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestHeader("Idempotency-Key") String key,
      @RequestBody Map<String, String> body) {
    admission.check(jwt.getSubject());
    String mode = body.getOrDefault("mode", "NOTES");
    if (!Set.of("NOTES", "OUTLINE", "QUIZ", "REVIEW").contains(mode)) Support.bad("未知学习资料类型");
    return jobs.submit(
        jwt.getSubject(),
        id,
        body.get("assetId"),
        null,
        "ANALYZE",
        Map.of(
            "mode",
            mode,
            "question",
            Support.text(body.getOrDefault("goal", "梳理主要知识点、结论及学习要点"), 2000)),
        key);
  }

  @GetMapping("/courses/{id}/conversations")
  public Object chats(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return library.conversations(jwt.getSubject(), id);
  }

  @PostMapping("/courses/{id}/conversations")
  public Object chat(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestBody Map<String, String> body) {
    return library.createConversation(
        jwt.getSubject(), id, body.getOrDefault("title", "学习答疑"), body.get("assetId"));
  }

  @GetMapping("/conversations/{id}/messages")
  public Object messages(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return library.messages(jwt.getSubject(), id);
  }

  @PostMapping("/conversations/{id}/messages")
  public Object ask(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestHeader("Idempotency-Key") String key,
      @RequestBody Map<String, String> body) {
    admission.check(jwt.getSubject());
    var chat = library.conversation(jwt.getSubject(), id);
    return jobs.submit(
        jwt.getSubject(),
        (String) chat.get("course_id"),
        null,
        id,
        "ASK",
        Map.of("question", Support.text(body.get("question"), 2000)),
        key);
  }

  @GetMapping("/courses/{id}/jobs")
  public Object jobs(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return jobs.list(jwt.getSubject(), id);
  }

  @GetMapping("/jobs/{id}")
  public Object job(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return jobs.get(jwt.getSubject(), id);
  }

  @GetMapping("/jobs/{id}/usage")
  public Object usage(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return budget.usage(jwt.getSubject(), id, jobs);
  }

  @PostMapping("/jobs/{id}/cancel")
  public void cancel(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    jobs.cancel(jwt.getSubject(), id);
  }

  @PostMapping("/jobs/{id}/retry")
  public Object retry(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    admission.check(jwt.getSubject());
    return jobs.retry(jwt.getSubject(), id);
  }

  @GetMapping(value = "/jobs/{id}/events", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
  public SseEmitter events(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestParam(defaultValue = "0") long after) {
    return events.open(jwt.getSubject(), id, after);
  }

  @GetMapping("/courses/{id}/artifacts")
  public Object artifacts(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return artifacts.list(jwt.getSubject(), id);
  }

  @PutMapping("/artifacts/{id}")
  public void edit(
      @AuthenticationPrincipal Jwt jwt,
      @PathVariable String id,
      @RequestBody Map<String, Object> body) {
    artifacts.edit(
        jwt.getSubject(),
        id,
        ((Number) body.get("revision")).intValue(),
        (String) body.get("markdown"));
  }

  @GetMapping("/artifacts/{id}/revisions")
  public Object revisions(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    return artifacts.revisions(jwt.getSubject(), id);
  }

  @GetMapping("/artifacts/{id}/export")
  public ResponseEntity<byte[]> export(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    var artifact = artifacts.get(jwt.getSubject(), id);
    var body = codec.object((String) artifact.get("body"));
    String markdown = MaterialMarkdown.render(body);
    return ResponseEntity.ok()
        .contentType(MediaType.parseMediaType("text/markdown;charset=UTF-8"))
        .header("Content-Disposition", "attachment; filename=learning-notes.md")
        .body(markdown.getBytes(StandardCharsets.UTF_8));
  }

  @GetMapping("/budget")
  public Object budget(@AuthenticationPrincipal Jwt jwt) {
    return budget.summary();
  }
}
