package cn.hm.videoatlas;

import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** Partial extraction is readable as a preview, never as a fully published RAG index. */
@Service
public class EvidencePreviewService {
  private final JdbcTemplate db;
  private final JobService jobs;
  private final LibraryService library;
  private final Support codec;
  public EvidencePreviewService(JdbcTemplate db,JobService jobs,LibraryService library,Support codec) {
    this.db=db;this.jobs=jobs;this.library=library;this.codec=codec;
  }

  @Transactional
  @SuppressWarnings("unchecked")
  public void publish(String id,String worker,int generation,List<Map<String,Object>> spans) {
    db.queryForMap("SELECT id FROM work_job WHERE id=? FOR UPDATE",id);
    var job=jobs.requireLease(id,worker,generation);
    if(!"INGEST".equals(job.get("kind"))||spans==null||spans.size()>200)Support.bad("预览片段不合法");
    var payload=codec.object((String)job.get("payload"));jobs.validateSources(payload,true);
    var source=((List<Map<String,Object>>)payload.get("sources")).get(0);
    if (spans.isEmpty()) return;
    var args = new ArrayList<Object>(spans.size() * 10);
    for(var span:spans) {
      String spanId=Support.text((String)span.get("id"),100),text=Support.text((String)span.get("text"),6000);
      long start=((Number)span.getOrDefault("start_ms",0)).longValue(),end=((Number)span.getOrDefault("end_ms",0)).longValue();
      if(start<0||end<start||end>7200000)Support.bad("预览时间范围不合法");
      Collections.addAll(args, id, generation, source.get("id"), source.get("revision"), spanId,
          start, end, span.get("page"), text, span.getOrDefault("source", "ASR"));
    }
    db.update(
        "INSERT INTO processing_preview(job_id,generation,asset_id,revision,span_id,start_ms,end_ms,page_no,text_body,source) VALUES "
            + String.join(",", Collections.nCopies(spans.size(), "(?,?,?,?,?,?,?,?,?,?)"))
            + " ON DUPLICATE KEY UPDATE text_body=VALUES(text_body),start_ms=VALUES(start_ms),end_ms=VALUES(end_ms)",
        args.toArray());
  }

  public Map<String,Object> get(String owner,String asset) {
    var row=library.asset(owner,asset);
    if("READY".equals(row.get("state")))return Map.of("complete",true,"spans",library.spans(owner,asset));
    var spans=db.queryForList("SELECT p.* FROM processing_preview p JOIN work_job j ON j.id=p.job_id AND j.generation=p.generation WHERE p.asset_id=? AND p.revision=? AND j.owner_id=? AND j.state='RUNNING' ORDER BY p.start_ms,p.page_no,p.span_id",asset,row.get("revision"),owner);
    return Map.of("complete",false,"coverage","partial","spans",spans);
  }

  @Transactional(readOnly = true)
  public Map<String,Object> search(String owner, String asset, String query) {
    var row = library.asset(owner,asset);
    var text = Support.text(query,120);
    var like = "%" + text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%";
    int revision = ((Number)row.get("revision")).intValue();
    Integer published = db.queryForObject(
        "SELECT MAX(revision) FROM asset_publication WHERE asset_id=?",Integer.class,asset);
    if (published != null) {
      var matches = db.queryForList(
          "SELECT * FROM evidence_span WHERE asset_id=? AND revision=?"
              + " AND LOWER(text_body) LIKE LOWER(?) ESCAPE '!' ORDER BY start_ms,span_id LIMIT 24",
          asset, published, like);
      return Map.of("coverage","published","revision",published,"spans",matches);
    }
    var candidates = db.queryForList(
        "SELECT id,generation FROM work_job WHERE owner_id=? AND asset_id=? AND kind='INGEST'"
            + " AND state='RUNNING' AND lease_until>=? ORDER BY created DESC LIMIT 1",
        owner, asset, Support.now());
    if (candidates.isEmpty()) return Map.of("coverage","none","spans",List.of());
    var current = candidates.get(0);
    String scope = " FROM processing_preview WHERE job_id=? AND generation=? AND asset_id=?"
        + " AND revision=? AND source='ASR'";
    Object[] args = {current.get("id"),current.get("generation"),asset,revision};
    long covered = db.queryForObject("SELECT COALESCE(MAX(end_ms),0)" + scope, Long.class, args);
    var matches = db.queryForList(
        "SELECT span_id,text_body,start_ms,end_ms,source" + scope
            + " AND LOWER(text_body) LIKE LOWER(?) ESCAPE '!' ORDER BY start_ms,span_id LIMIT 24",
        args[0],args[1],args[2],args[3],like);
    return Map.of("coverage",covered > 0 ? "partial_transcript" : "none",
        "revision",revision,"generation",current.get("generation"),"covered_until_ms",covered,"spans",matches);
  }
}
