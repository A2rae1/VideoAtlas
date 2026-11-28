package cn.hm.videoatlas;

import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class ArtifactService {
  private final JdbcTemplate db;
  private final JobService jobs;
  private final LibraryService library;
  private final Support codec;
  private final VisualEvidenceService visuals;

  public ArtifactService(JdbcTemplate db, JobService jobs, LibraryService library, Support codec, VisualEvidenceService visuals) {
    this.db = db;
    this.jobs = jobs;
    this.library = library;
    this.codec = codec;
    this.visuals = visuals;
  }

  @Transactional
  @SuppressWarnings("unchecked")
  public void complete(String id, String worker, int generation, Map<String, Object> result) {
    // Locking reads must precede any consistent read: an RR snapshot can otherwise hide
    // cancellation.
    var job = db.queryForMap("SELECT * FROM work_job WHERE id=? FOR UPDATE", id);
    if (!job.get("state").equals("RUNNING")
        || !worker.equals(job.get("worker_id"))
        || ((Number) job.get("generation")).intValue() != generation
        || Support.number(job, "lease_until") < Support.now()) Support.conflict("任务租约已失效");
    String kind = (String) job.get("kind");
    var payload = codec.object((String) job.get("payload"));
    jobs.validateSources(payload, kind.equals("INGEST"));
    result = new LinkedHashMap<>(result);
    if (!kind.equals("INGEST")) validateCitations(id, payload, result);
    String body = codec.json(result);
    if (body.length() > 3_000_000) Support.bad("任务结果过大");
    if (kind.equals("INGEST")) {
      if (!JobService.indexKey(id, generation).equals(result.get("index_key")))
        Support.conflict("索引发布代次不匹配");
      String parser = Support.text((String) result.get("parser_fingerprint"), 64);
      String embedding = Support.text((String) result.get("embedding_model"), 180);
      var source = ((List<Map<String, Object>>) payload.get("sources")).get(0);
      var spans = (List<Map<String, Object>>) result.get("spans");
      boolean visualOnly = Boolean.TRUE.equals(result.get("visual_only"));
      boolean validVisualOnly =
          visualOnly && "VIDEO".equals(source.get("kind"))
              && "visual-only".equals(result.get("retrieval_backend"));
      if (spans == null || spans.size() > 8000
          || (spans.isEmpty() && !validVisualOnly)
          || (visualOnly && (!validVisualOnly || !spans.isEmpty())))
        Support.bad("片段结果不合法");
      db.queryForMap("SELECT id FROM asset WHERE id=? FOR UPDATE", source.get("id"));
      jobs.validateSources(payload, true);
      db.update(
          "DELETE FROM evidence_span WHERE asset_id=? AND revision=?",
          source.get("id"),
          source.get("revision"));
      insertSpans(source, spans);
      db.update(
          "UPDATE asset SET state='READY',index_key=?,parser_fingerprint=?,embedding_model=? WHERE"
              + " id=? AND revision=?",
          result.get("index_key"),
          parser,
          embedding,
          source.get("id"),
          source.get("revision"));
      db.update("DELETE FROM processing_preview WHERE job_id=?",id);
    } else if (kind.equals("ASK")) {
      String answer = String.valueOf(result.getOrDefault("answer", ""));
      if (result.get("supplementary") instanceof String extra && !extra.isBlank())
        answer += "\n\n### 补充解释\n" + extra;
      db.update(
          "INSERT INTO message VALUES(?,?,'assistant',?,?,?,?)",
          Support.id(),
          job.get("conversation_id"),
          answer,
          codec.json(result.getOrDefault("citations", List.of())),
          id,
          Support.now());
    } else {
      String artifact = Support.id();
      db.update(
          "INSERT INTO learning_artifact VALUES(?,?,?,?,?,?,1,?,?,?,?)",
          artifact,
          job.get("owner_id"),
          job.get("course_id"),
          id,
          String.valueOf(result.getOrDefault("title", "学习资料")),
          payload.getOrDefault("mode", kind),
          body,
          codec.json(payload.get("sources")),
          Support.now(),
          Support.now());
      db.update("INSERT INTO artifact_revision VALUES(?,1,?,?)", artifact, body, Support.now());
    }
    db.update(
        "UPDATE work_job SET state='SUCCEEDED',result=?,progress=100,lease_until=0,updated=? WHERE"
            + " id=? AND generation=?",
        body,
        Support.now(),
        id,
        generation);
    jobs.event(id, generation, "complete", "status", Map.of("state", "SUCCEEDED", "progress", 100));
  }

  private void insertSpans(Map<String, Object> source, List<Map<String, Object>> spans) {
    int batchSize = 128;
    for (int offset = 0; offset < spans.size(); offset += batchSize) {
      var batch = spans.subList(offset, Math.min(offset + batchSize, spans.size()));
      var args = new ArrayList<Object>(batch.size() * 8);
      for (var span : batch) {
        args.add(source.get("id"));
        args.add(source.get("revision"));
        args.add(Support.text((String) span.get("id"), 100));
        args.add(span.getOrDefault("start_ms", 0));
        args.add(span.getOrDefault("end_ms", 0));
        args.add(span.get("page"));
        args.add(Support.text((String) span.get("text"), 6000));
        args.add(span.getOrDefault("source", "ASR"));
      }
      db.update(
          "INSERT INTO evidence_span(asset_id,revision,span_id,start_ms,end_ms,page_no,text_body,source) VALUES "
              + String.join(",", Collections.nCopies(batch.size(), "(?,?,?,?,?,?,?,?)")),
          args.toArray());
    }
  }

  public List<Map<String, Object>> list(String owner, String course) {
    library.course(owner, course);
    return db.queryForList(
        "SELECT * FROM learning_artifact WHERE owner_id=? AND course_id=? ORDER BY updated DESC",
        owner,
        course);
  }

  public Map<String, Object> get(String owner, String id) {
    var rows =
        db.queryForList("SELECT * FROM learning_artifact WHERE id=? AND owner_id=?", id, owner);
    if (rows.isEmpty()) Support.missing();
    return rows.get(0);
  }

  private record SourceVersion(String asset, int revision) {}
  private record Citation(SourceVersion version, String span, String quote, Map<String, Object> fields) {}
  private record CitedSection(Map<String, Object> fields, List<Citation> citations) {}

  @SuppressWarnings("unchecked")
  private void validateCitations(String jobId, Map<String, Object> payload, Map<String, Object> result) {
    var sourceNames = new HashMap<SourceVersion, Object>();
    for (var source : (List<Map<String, Object>>) payload.get("sources")) {
      sourceNames.put(new SourceVersion((String) source.get("id"),
          ((Number) source.get("revision")).intValue()), source.get("name"));
    }
    var sections = new ArrayList<CitedSection>();
    sections.add(citedSection(result, sourceNames));
    if (result.containsKey("chapters")) {
      Object rawChapters = result.get("chapters");
      if (!(rawChapters instanceof List<?> chapters) || chapters.size() > 400) {
        throw new org.springframework.web.server.ResponseStatusException(
            org.springframework.http.HttpStatus.BAD_REQUEST, "分段资料不合法或过多");
      }
      var verifiedChapters = new ArrayList<Map<String, Object>>();
      for (Object rawChapter : chapters) {
        if (!(rawChapter instanceof Map<?, ?>)) Support.bad("分段资料不合法");
        var chapter = new LinkedHashMap<>((Map<String, Object>) rawChapter);
        if (chapter.containsKey("chapters")) Support.bad("不支持嵌套分段");
        sections.add(citedSection(chapter, sourceNames));
        verifiedChapters.add(chapter);
      }
      result.put("chapters", verifiedChapters);
    }

    var requested = new HashMap<SourceVersion, Set<String>>();
    for (var section : sections) {
      for (var citation : section.citations()) {
        if ("VISUAL".equals(citation.fields().get("source"))) continue;
        requested.computeIfAbsent(citation.version(), ignored -> new LinkedHashSet<>()).add(citation.span());
      }
    }
    var evidence = new HashMap<SourceVersion, Map<String, Map<String, Object>>>();
    requested.forEach((version, ids) -> evidence.put(version, loadEvidence(version, List.copyOf(ids))));
    for (var section : sections) {
      var verified = new ArrayList<Map<String, Object>>();
      for (var citation : section.citations()) {
        if ("VISUAL".equals(citation.fields().get("source"))) {
          verified.add(visuals.validate(jobId,citation.fields(),sourceNames.get(citation.version())));
          continue;
        }
        var row = evidence.get(citation.version()).get(citation.span());
        if (row == null || !((String) row.get("text_body")).contains(citation.quote()))
          Support.bad("引用与资料原文不一致");
        var fields = citation.fields();
        fields.put("asset_name", sourceNames.get(citation.version()));
        fields.put("start_ms", row.get("start_ms"));
        fields.put("end_ms", row.get("end_ms"));
        fields.put("page", row.get("page_no"));
        fields.put("source", row.get("source"));
        verified.add(fields);
      }
      section.fields().put("citations", verified);
    }
  }

  @SuppressWarnings("unchecked")
  private CitedSection citedSection(Map<String, Object> section, Map<SourceVersion, Object> sources) {
    Support.text((String) section.get("answer"), 100000);
    Object raw = section.getOrDefault("citations", List.of());
    if (!(raw instanceof List<?>)) Support.bad("引用格式不合法");
    var items = (List<?>) raw;
    if (items.size() > 16 || (!"insufficient".equals(section.get("answer_type")) && items.isEmpty()))
      Support.bad("回答缺少有效引用");
    var citations = new ArrayList<Citation>();
    for (Object item : items) {
      if (!(item instanceof Map<?, ?>)) Support.bad("引用格式不合法");
      var fields = new LinkedHashMap<>((Map<String, Object>) item);
      var version = new SourceVersion(fields.get("asset_id") instanceof String id ? id : "",
          fields.get("revision") instanceof Number n ? n.intValue() : -1);
      if (!sources.containsKey(version)) Support.bad("引用不属于本次资料版本");
      if (!(fields.get("revision") instanceof Number n) || n.doubleValue() != version.revision())
        Support.bad("引用版本不合法");
      String span = Support.text(fields.get("VISUAL".equals(fields.get("source")) ? "frame_id" : "span_id") instanceof String id ? id : null, 100);
      String quote = Support.text(fields.get("quote") instanceof String text ? text : null, 120);
      citations.add(new Citation(version, span, quote, fields));
    }
    return new CitedSection(section, citations);
  }

  private Map<String, Map<String, Object>> loadEvidence(SourceVersion version, List<String> ids) {
    int batchSize = 128;
    var evidence = new HashMap<String, Map<String, Object>>();
    for (int offset = 0; offset < ids.size(); offset += batchSize) {
      var batch = ids.subList(offset, Math.min(offset + batchSize, ids.size()));
      var args = new ArrayList<Object>(List.of(version.asset(), version.revision()));
      args.addAll(batch);
      var rows = db.queryForList(
          "SELECT span_id,text_body,start_ms,end_ms,page_no,source FROM evidence_span WHERE asset_id=?"
              + " AND revision=? AND span_id IN (" + String.join(",", Collections.nCopies(batch.size(), "?")) + ")",
          args.toArray());
      for (var row : rows) evidence.put((String) row.get("span_id"), row);
    }
    return evidence;
  }

  public List<Map<String, Object>> revisions(String owner, String id) {
    get(owner, id);
    return db.queryForList(
        "SELECT revision,body,created FROM artifact_revision WHERE artifact_id=? ORDER BY revision"
            + " DESC",
        id);
  }

  @Transactional
  public void edit(String owner, String id, int revision, String markdown) {
    var artifact = get(owner, id);
    var content = new LinkedHashMap<>(codec.object((String) artifact.get("body")));
    content.put("markdown", Support.text(markdown, 100000));
    String body = codec.json(content);
    if (db.update(
            "UPDATE learning_artifact SET body=?,revision=revision+1,updated=? WHERE id=? AND"
                + " owner_id=? AND revision=?",
            body,
            Support.now(),
            id,
            owner,
            revision)
        != 1) Support.conflict("笔记已被修改，请刷新");
    db.update(
        "INSERT INTO artifact_revision VALUES(?,?,?,?)", id, revision + 1, body, Support.now());
  }
}
