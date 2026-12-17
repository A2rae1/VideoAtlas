package cn.hm.videoatlas;

import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class JobService {
  public static final int EVENT_PAGE_SIZE = 300;
  public static final int BACKGROUND_CAPACITY = 8;
  public static final int TOTAL_CAPACITY = 10;
  private final JdbcTemplate db;
  private final Support codec;
  private final LibraryService library;
  @Value("${atlas.queue}")
  private String queueMode;
  private static final Set<String> TERMINAL = Set.of("SUCCEEDED", "FAILED", "CANCELLED");

  public JobService(JdbcTemplate db, Support codec, LibraryService library) {
    this.db = db;
    this.codec = codec;
    this.library = library;
  }

  public Map<String, Object> get(String owner, String id) {
    var rows = db.queryForList("SELECT * FROM work_job WHERE id=? AND owner_id=?", id, owner);
    if (rows.isEmpty()) Support.missing();
    return rows.get(0);
  }

  public List<Map<String, Object>> list(String owner, String course) {
    library.course(owner, course);
    return db.queryForList(
        "SELECT"
            + " id,course_id,conversation_id,generation,kind,state,stage,progress,error_code,created,updated"
            + " FROM work_job WHERE owner_id=? AND course_id=? ORDER BY created DESC LIMIT 80",
        owner,
        course);
  }

  @Transactional
  public Map<String, Object> submit(
      String owner,
      String course,
      String asset,
      String chat,
      String kind,
      Map<String, Object> input,
      String key) {
    library.course(owner, course);
    key = Support.sha(Support.text(key, 80));
    db.queryForMap("SELECT id FROM atlas_user WHERE id=? FOR UPDATE", owner);
    if (!Set.of("INGEST", "ANALYZE", "ASK", "GRADE").contains(kind)) Support.bad("未知任务类型");
    var payload = new LinkedHashMap<>(input);
    if (chat != null) {
      var c = library.conversation(owner, chat);
      if (!course.equals(c.get("course_id"))) Support.bad("会话不属于课程");
      asset = (String) c.get("asset_id");
    }
    if (asset != null && !course.equals(library.asset(owner, asset).get("course_id")))
      Support.bad("资料不属于课程");
    var contract = new LinkedHashMap<String, Object>();
    contract.put("kind", kind);
    contract.put("course", course);
    contract.put("asset", asset);
    contract.put("conversation", chat);
    contract.put("input", input);
    String fingerprint = Support.sha(codec.json(contract));
    var prior =
        db.queryForList(
            "SELECT * FROM work_job WHERE owner_id=? AND idempotency_key=?", owner, key);
    if (!prior.isEmpty()) {
      if (!fingerprint.equals(prior.get(0).get("fingerprint"))) Support.conflict("幂等键已用于不同请求");
      return prior.get(0);
    }
    if (kind.equals("INGEST")) {
      if (asset == null) Support.bad("需要已上传的单个资料");
      noActiveIngest(asset, null);
      library.prepareIngest(owner, asset);
    }
    var sources = library.sourceManifest(owner, course, asset, !kind.equals("INGEST"));
    if (sources.isEmpty()) Support.conflict("请先上传并解析资料");
    if (kind.equals("INGEST")
        && (asset == null || sources.size() != 1 || sources.get(0).get("object_key") == null))
      Support.bad("需要已上传的单个资料");
    payload.put("sources", sources);
    payload.put("owner", owner);
    payload.put("course", course);
    String traceparent = TraceService.parent();
    if (traceparent != null) payload.put("traceparent", traceparent);
    payload.put(
        "corrections",
        kind.equals("INGEST")
            ? db.queryForList(
                "SELECT span_id,text_body,parser_fingerprint FROM correction WHERE asset_id=? AND"
                    + " revision=?",
                asset,
                sources.get(0).get("revision"))
            : List.of());
    if (chat != null)
      payload.put(
          "history",
          db.queryForList(
              "SELECT role,body FROM message WHERE conversation_id=? ORDER BY created DESC,id DESC"
                  + " LIMIT 12",
              chat));
    String body = codec.json(payload);
    checkCapacity(owner, kind);
    String id = Support.id();
    long now = Support.now();
    db.update(
        "INSERT INTO"
            + " work_job(id,owner_id,course_id,asset_id,conversation_id,kind,payload,fingerprint,idempotency_key,state,created,updated,deadline_at)"
            + " VALUES(?,?,?,?,?,?,?,?,?,'QUEUED',?,?,?)",
        id,
        owner,
        course,
        asset,
        chat,
        kind,
        body,
        fingerprint,
        key,
        now,
        now,
        deadline(kind, now));
    // Local delivery has no external side effect. Commit readiness and receipt together.
    boolean localAsk = "local".equals(queueMode) && kind.equals("ASK");
    if (localAsk) ready(id, 1);
    db.update(
        "INSERT INTO dispatch_outbox(id,job_id,generation,state) VALUES(?,?,1,?)",
        Support.id(),
        id,
        localAsk ? "SENT" : "PENDING");
    if (chat != null)
      db.update(
          "INSERT INTO message VALUES(?,?,'user',?,'[]',?,?)",
          Support.id(),
          chat,
          input.getOrDefault("question", ""),
          id,
          now);
    event(id, 1, "submitted", "status", Map.of("state", localAsk ? "READY" : "QUEUED", "progress", 0));
    return get(owner, id);
  }

  @Transactional
  public void cancel(String owner, String id) {
    get(owner, id);
    int n =
        db.update(
            "UPDATE work_job SET"
                + " state='CANCELLED',generation=generation+1,worker_id=NULL,lease_until=0,updated=?"
                + " WHERE id=? AND state IN ('QUEUED','READY','RUNNING')",
            Support.now(),
            id);
    if (n > 0) {
      db.update("DELETE FROM processing_preview WHERE job_id=?",id);
      var row = get(owner, id);
      event(
          id,
          ((Number) row.get("generation")).intValue(),
          "cancelled",
          "status",
          Map.of("state", "CANCELLED"));
    }
  }

  @Transactional
  public Map<String, Object> retry(String owner, String id) {
    get(owner, id);
    db.queryForMap("SELECT id FROM atlas_user WHERE id=? FOR UPDATE", owner);
    var row =
        db.queryForMap("SELECT * FROM work_job WHERE id=? AND owner_id=? FOR UPDATE", id, owner);
    if (!Set.of("FAILED", "CANCELLED").contains(row.get("state"))) Support.conflict("只能重试失败或取消的任务");
    checkCapacity(owner, (String) row.get("kind"));
    if (row.get("kind").equals("INGEST")) noActiveIngest((String) row.get("asset_id"), id);
    validateSources(codec.object((String) row.get("payload")), row.get("kind").equals("INGEST"));
    int generation = ((Number) row.get("generation")).intValue() + 1;
    db.update(
        "UPDATE work_job SET"
            + " state='QUEUED',generation=?,attempts=0,retry_round=retry_round+1,worker_id=NULL,lease_until=0,progress=0,stage='',error_code=NULL,result=NULL,updated=?,deadline_at=?"
            + " WHERE id=?",
        generation,
        Support.now(),
        deadline((String) row.get("kind"), Support.now()),
        id);
    db.update(
        "INSERT INTO dispatch_outbox(id,job_id,generation,state) VALUES(?,?,?,'PENDING')",
        Support.id(),
        id,
        generation);
    event(id, generation, "retry", "status", Map.of("state", "QUEUED"));
    return get(owner, id);
  }

  @Transactional
  public void ready(String id, int generation) {
    db.update(
        "UPDATE work_job SET state='READY',updated=?,dispatch_traceparent=? WHERE id=? AND"
            + " generation=? AND state='QUEUED'",
        Support.now(),
        TraceService.parent(),
        id,
        generation);
  }

  @Transactional
  public Map<String, Object> claim(String worker) {
    return claim(worker, List.of("INGEST", "ASK", "ANALYZE", "GRADE"));
  }

  @Transactional
  public Map<String, Object> claim(String worker, List<String> kinds) {
    worker = Support.text(worker, 80);
    if (kinds == null
        || kinds.isEmpty()
        || kinds.size() > 4
        || !Set.of("INGEST", "ASK", "ANALYZE", "GRADE").containsAll(kinds)) Support.bad("工作类型不合法");
    long now = Support.now();
    var args = new ArrayList<Object>();
    args.add(now);
    args.add(now);
    args.addAll(kinds);
    var rows =
        db.queryForList(
            "SELECT id FROM work_job WHERE (state='READY' OR (state='RUNNING' AND lease_until<?))"
                + " AND attempts<5 AND (deadline_at=0 OR deadline_at>?) AND kind IN ("
                + String.join(",", Collections.nCopies(kinds.size(), "?"))
                + ") ORDER BY created LIMIT 8",
            args.toArray());
    for (var candidate : rows) {
      String id = (String) candidate.get("id");
      int n =
          db.update(
              "UPDATE work_job SET"
                  + " state='RUNNING',worker_id=?,lease_until=?,generation=generation+1,attempts=attempts+1,total_attempts=total_attempts+1,updated=?"
                  + " WHERE id=? AND attempts<5 AND (deadline_at=0 OR deadline_at>?)"
                  + " AND (state='READY' OR (state='RUNNING' AND lease_until<?))",
              worker,
              now + 60000,
              now,
              id,
              now,
              now);
      if (n == 1) {
        var job = db.queryForMap("SELECT * FROM work_job WHERE id=?", id);
        if (job.get("kind").equals("INGEST"))
          job.put("index_key", indexKey(id, ((Number) job.get("generation")).intValue()));
        event(
            id,
            ((Number) job.get("generation")).intValue(),
            "claimed",
            "status",
            Map.of("state", "RUNNING"));
        return job;
      }
    }
    return Map.of();
  }

  public boolean heartbeat(String job, String worker, int generation) {
    return db.update(
            "UPDATE work_job SET lease_until=?,updated=? WHERE id=? AND generation=? AND"
                + " worker_id=? AND state='RUNNING' AND lease_until>=?"
                + " AND (deadline_at=0 OR deadline_at>?)",
            Support.now() + 60000,
            Support.now(),
            job,
            generation,
            worker,
            Support.now(),
            Support.now())
        == 1;
  }

  public Map<String, Object> requireLease(String id, String worker, int generation) {
    var rows =
        db.queryForList(
            "SELECT * FROM work_job WHERE id=? AND worker_id=? AND generation=? AND state='RUNNING'"
                + " AND lease_until>=? AND (deadline_at=0 OR deadline_at>?)",
            id,
            worker,
            generation,
            Support.now(),
            Support.now());
    if (rows.isEmpty()) Support.conflict("任务租约已失效");
    return rows.get(0);
  }

  @Transactional
  public void progress(
      String id, String worker, int generation, String key, String kind, Map<String, Object> body) {
    var current = db.queryForMap("SELECT * FROM work_job WHERE id=? FOR UPDATE", id);
    requireCurrentLease(current, worker, generation);
    if (!Set.of("status", "token", "tool", "warning").contains(kind)) Support.bad("未知事件类型");
    if (kind.equals("status")) {
      int value = body.get("progress") instanceof Number n ? n.intValue() : 0;
      db.update(
          "UPDATE work_job SET stage=?,progress=?,updated=? WHERE id=? AND generation=? AND"
              + " worker_id=? AND state='RUNNING'",
          String.valueOf(body.getOrDefault("stage", "处理中")),
          Math.min(99, Math.max(0, value)),
          Support.now(),
          id,
          generation,
          worker);
    }
    event(id, generation, Support.text(key, 100), kind, body);
  }

  static void requireCurrentLease(Map<String, Object> row, String worker, int generation) {
    long now = Support.now();
    long deadline = ((Number) row.get("deadline_at")).longValue();
    if (!"RUNNING".equals(row.get("state")) || !worker.equals(row.get("worker_id"))
        || ((Number) row.get("generation")).intValue() != generation
        || ((Number) row.get("lease_until")).longValue() < now
        || (deadline > 0 && deadline <= now)) Support.conflict("任务租约已失效");
  }

  public void event(String id, int generation, String key, String kind, Object body) {
    try {
      db.update(
          "INSERT INTO job_event(job_id,generation,event_key,kind,body,created)"
              + " VALUES(?,?,?,?,?,?)",
          id,
          generation,
          key,
          kind,
          codec.json(body),
          Support.now());
    } catch (org.springframework.dao.DuplicateKeyException ignored) {
    }
  }

  public List<Map<String, Object>> events(String owner, String id, long after) {
    get(owner, id);
    return db.queryForList(
        "SELECT * FROM job_event WHERE job_id=? AND seq>? ORDER BY seq LIMIT ?", id, after, EVENT_PAGE_SIZE);
  }

  public static String indexKey(String id, int generation) {
    return Support.sha(id + ":" + generation);
  }

  // Caller holds atlas_user FOR UPDATE: submissions and retries share the same capacity fence.
  private void checkCapacity(String owner, String kind) {
    int ceiling = kind.equals("ASK") ? TOTAL_CAPACITY : BACKGROUND_CAPACITY;
    if (db.queryForObject("SELECT COUNT(*) FROM work_job WHERE owner_id=? AND state IN ('QUEUED','READY','RUNNING')",Integer.class,owner)>=ceiling)
      Support.conflict("已有较多任务，请等待或取消");
  }

  private static long deadline(String kind, long now) {
    // One budget includes queue wait, lease recovery, tools and model retries.
    // An explicit user retry starts a new, separately counted round.
    return now + switch (kind) {
      case "ASK" -> 600_000L;
      case "INGEST" -> 14_400_000L;
      default -> 3_600_000L;
    };
  }

  @Transactional
  public void expireJobs() {
    long now = Support.now();
    for (var candidate : db.queryForList(
        "SELECT id FROM work_job WHERE state IN ('QUEUED','READY','RUNNING') AND"
            + " ((deadline_at>0 AND deadline_at<=?) OR (state='RUNNING' AND lease_until<? AND attempts>=5))"
            + " ORDER BY updated LIMIT 100", now, now)) {
      String id = (String) candidate.get("id");
      var row = db.queryForMap("SELECT * FROM work_job WHERE id=? FOR UPDATE", id);
      if (TERMINAL.contains(row.get("state"))) continue;
      long limit = ((Number) row.get("deadline_at")).longValue();
      boolean timedOut = limit > 0 && limit <= now;
      boolean exhausted = row.get("state").equals("RUNNING")
          && ((Number) row.get("lease_until")).longValue() < now
          && ((Number) row.get("attempts")).intValue() >= 5;
      if (!timedOut && !exhausted) continue;
      String code = timedOut ? "TASK_DEADLINE" : "RETRY_LIMIT";
      db.update("UPDATE work_job SET state='FAILED',error_code=?,worker_id=NULL,lease_until=0,updated=? WHERE id=?",
          code, now, id);
      db.update("DELETE FROM processing_preview WHERE job_id=?", id);
      event(id, ((Number) row.get("generation")).intValue(), "expired", "status",
          Map.of("state", "FAILED", "code", code));
    }
  }

  private void noActiveIngest(String asset, String except) {
    if (db.queryForObject(
            "SELECT COUNT(*) FROM work_job WHERE asset_id=? AND kind='INGEST'"
                + " AND state IN ('QUEUED','READY','RUNNING') AND id<>?",
            Integer.class,
            asset,
            except == null ? "" : except)
        > 0) Support.conflict("该资料已有解析任务，请等待或取消");
  }

  @SuppressWarnings("unchecked")
  public void validateSources(Map<String, Object> payload, boolean forIngest) {
    var sources = (List<Map<String, Object>>) payload.get("sources");
    for (var source : sources) {
      var row =
          db.queryForMap(
              "SELECT revision FROM asset WHERE id=? AND owner_id=? FOR UPDATE",
              source.get("id"),
              payload.get("owner"));
      int revision = ((Number) source.get("revision")).intValue();
      if (forIngest) {
        if (((Number) row.get("revision")).intValue() != revision) Support.conflict("资料版本已变化，请重新提交任务");
      } else {
        var published = db.queryForList(
            "SELECT index_key FROM asset_publication WHERE asset_id=? AND revision=? FOR UPDATE",
            String.class, source.get("id"), revision);
        if (published.isEmpty() || !Objects.equals(published.get(0), source.get("index_key")))
          Support.conflict("资料版本已变化，请重新提交任务");
      }
    }
  }

  @Transactional
  public void fail(String id, String worker, int generation, String code) {
    db.queryForMap("SELECT id FROM work_job WHERE id=? FOR UPDATE",id);
    requireLease(id, worker, generation);
    db.update(
        "UPDATE work_job SET state='FAILED',error_code=?,lease_until=0,updated=? WHERE id=? AND"
            + " generation=? AND worker_id=? AND state='RUNNING'",
        Support.text(code, 60),
        Support.now(),
        id,
        generation,worker);
    db.update("DELETE FROM processing_preview WHERE job_id=?",id);
    event(id, generation, "failed", "status", Map.of("state", "FAILED", "code", code));
  }
}
