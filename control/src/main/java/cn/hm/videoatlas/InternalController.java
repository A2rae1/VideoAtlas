package cn.hm.videoatlas;

import jakarta.servlet.http.HttpServletRequest;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/internal")
public class InternalController {
  private final String secret;
  private final JobService jobs;
  private final ArtifactService artifacts;
  private final BudgetService budget;
  private final EvidencePreviewService previews;
  private final IndexReferences indexes;
  private final VisualEvidenceService visuals;

  public record Lease(String worker, int generation) {}

  public InternalController(
      @Value("${atlas.internal}") String secret,
      JobService jobs,
      ArtifactService artifacts,
      BudgetService budget, EvidencePreviewService previews, IndexReferences indexes, VisualEvidenceService visuals) {
    if (secret.length() < 32)
      throw new IllegalStateException("Set project-owned ATLAS_INTERNAL_TOKEN");
    this.secret = secret;
    this.jobs = jobs;
    this.artifacts = artifacts;
    this.budget = budget;
    this.previews = previews;
    this.indexes = indexes;
    this.visuals = visuals;
  }

  private void authorize(HttpServletRequest request) {
    String actual = request.getHeader("X-Atlas-Internal");
    if (actual == null
        || !MessageDigest.isEqual(
            actual.getBytes(StandardCharsets.UTF_8), secret.getBytes(StandardCharsets.UTF_8)))
      throw new ResponseStatusException(HttpStatus.UNAUTHORIZED);
  }

  @PostMapping("/claim")
  public Map<String, Object> claim(@RequestBody Map<String, Object> body, HttpServletRequest req) {
    authorize(req);
    if (!body.containsKey("kinds")) return jobs.claim((String) body.get("worker"));
    if (!(body.get("kinds") instanceof List<?>)) Support.bad("工作类型不合法");
    var kinds = ((List<?>) body.get("kinds")).stream().map(String::valueOf).toList();
    return jobs.claim((String) body.get("worker"), kinds);
  }

  @PostMapping("/jobs/{id}/frames")
  public Object frames(@PathVariable String id,@RequestBody Map<String,Object> body,HttpServletRequest req) {
    authorize(req);
    return visuals.publish(id,(String)body.get("worker"),((Number)body.get("generation")).intValue(),body);
  }

  @PostMapping("/index-references")
  public Object indexReferences(HttpServletRequest req) {
    authorize(req);return Map.of("retained",indexes.retained());
  }

  @PostMapping("/jobs/{id}/heartbeat")
  public Map<String, Object> heartbeat(
      @PathVariable String id, @RequestBody Lease lease, HttpServletRequest req) {
    authorize(req);
    return Map.of("active", jobs.heartbeat(id, lease.worker(), lease.generation()));
  }

  @PostMapping("/jobs/{id}/events")
  public void event(
      @PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
    authorize(req);
    jobs.progress(
        id,
        (String) body.get("worker"),
        ((Number) body.get("generation")).intValue(),
        (String) body.get("key"),
        (String) body.get("kind"),
        cast(body.get("body")));
  }

  @PostMapping("/jobs/{id}/complete")
  public void complete(
      @PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
    authorize(req);
    artifacts.complete(
        id,
        (String) body.get("worker"),
        ((Number) body.get("generation")).intValue(),
        cast(body.get("result")));
  }

  @PostMapping("/jobs/{id}/preview")
  @SuppressWarnings("unchecked")
  public void preview(@PathVariable String id,@RequestBody Map<String,Object> body,HttpServletRequest req) {
    authorize(req);
    previews.publish(id,(String)body.get("worker"),((Number)body.get("generation")).intValue(),
        (List<Map<String,Object>>)body.get("spans"));
  }

  @PostMapping("/jobs/{id}/fail")
  public void fail(
      @PathVariable String id, @RequestBody Map<String, Object> body, HttpServletRequest req) {
    authorize(req);
    jobs.fail(
        id,
        (String) body.get("worker"),
        ((Number) body.get("generation")).intValue(),
        (String) body.get("code"));
  }

  @PostMapping("/budget/reserve")
  public Map<String, Object> reserve(
      @RequestBody Map<String, Object> body, HttpServletRequest req) {
    authorize(req);
    if (!(body.get("worker") instanceof String worker) || worker.isBlank()
        || !(body.get("generation") instanceof Number generation)
        || generation.doubleValue() != generation.intValue()) Support.bad("费用预留需要有效任务租约");
    return Map.of("call", budget.reserve((String)body.get("job"),(String)body.get("worker"),
        ((Number)body.get("generation")).intValue(),(String)body.get("model"),
        (String)body.getOrDefault("profile","standard")));
  }

  @PostMapping("/budget/settle")
  public void settle(@RequestBody Map<String, Object> body, HttpServletRequest req) {
    authorize(req);
    budget.settle(
        (String) body.get("call"),
        ((Number) body.getOrDefault("input", 0)).longValue(),
        ((Number) body.getOrDefault("output", 0)).longValue(),
        ((Number) body.getOrDefault("latency", 0)).longValue(),
        Boolean.TRUE.equals(body.get("not_sent")),
        ((Number)body.getOrDefault("reasoning",0)).longValue());
  }

  @SuppressWarnings("unchecked")
  private Map<String, Object> cast(Object value) {
    return (Map<String, Object>) value;
  }
}
