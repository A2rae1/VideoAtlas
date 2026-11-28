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
}
