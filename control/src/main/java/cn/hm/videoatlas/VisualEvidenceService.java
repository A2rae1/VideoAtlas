package cn.hm.videoatlas;

import java.io.ByteArrayInputStream;
import java.util.*;
import javax.imageio.ImageIO;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** Immutable pixel receipts, separate from transcribed/quoted language. */
@Service
public class VisualEvidenceService {
  private final JdbcTemplate db;
  private final JobService jobs;
  private final LibraryService library;
  private final BlobStore blobs;
  private final Support codec;

  public VisualEvidenceService(JdbcTemplate db, JobService jobs, LibraryService library,
      BlobStore blobs, Support codec) {
    this.db=db;this.jobs=jobs;this.library=library;this.blobs=blobs;this.codec=codec;
  }

  @Transactional
  @SuppressWarnings("unchecked")
  public Map<String,Object> publish(String jobId, String worker, int generation, Map<String,Object> input) {
    // The job lock serializes receipt limits, retries and cancellation with completion.
    db.queryForMap("SELECT id FROM work_job WHERE id=? FOR UPDATE",jobId);
    var job=jobs.requireLease(jobId,worker,generation);
    if (!"ASK".equals(job.get("kind"))) Support.bad("画面取证仅用于问答任务");
    var payload=codec.object((String)job.get("payload"));
    jobs.validateSources(payload,false);
    String asset=Support.text((String)input.get("asset_id"),36);
    var source=((List<Map<String,Object>>)payload.get("sources")).stream()
        .filter(s->asset.equals(s.get("id")) && "VIDEO".equals(s.get("kind"))).findFirst().orElse(null);
    if(source==null) Support.bad("画面不属于本次视频范围");
    if(!(input.get("revision") instanceof Number revision) || revision.doubleValue()!=((Number)source.get("revision")).intValue()
        || !source.get("content_hash").equals(input.get("video_sha"))) Support.bad("画面来源版本不匹配");
    if(!(input.get("time_ms") instanceof Number time) || time.doubleValue()!=time.longValue()
        || time.longValue()<0 || time.longValue()>=7_200_000) Support.bad("画面时间不合法");
    String encoded=Support.text((String)input.get("jpeg_base64"),700000);
    byte[] bytes;
    try {bytes=Base64.getDecoder().decode(encoded);}catch(IllegalArgumentException e){Support.bad("画面编码不合法");return Map.of();}
    if(bytes.length>512*1024 || bytes.length<4 || bytes[0]!=(byte)0xff || bytes[1]!=(byte)0xd8) Support.bad("画面大小或格式不合法");
    try(var imageInput=ImageIO.createImageInputStream(new ByteArrayInputStream(bytes))) {
      var readers=ImageIO.getImageReaders(imageInput);
      if(!readers.hasNext()) Support.bad("画面无法读取");
      var reader=readers.next();
      try {reader.setInput(imageInput);if(reader.getWidth(0)>1280 || reader.getHeight(0)>1280) Support.bad("画面尺寸超限");}
      finally {reader.dispose();}
    }catch(java.io.IOException e){Support.bad("画面无法读取");}
    String digest=Support.hexDigest(bytes);
    if(!digest.equals(input.get("frame_sha"))) Support.bad("画面校验和不一致");
    String id=Support.sha(jobId+"|"+asset+"|"+source.get("revision")+"|"+source.get("content_hash")+"|"+input.get("time_ms")+"|"+digest);
    var prior=db.queryForList("SELECT * FROM visual_receipt WHERE id=?",id);
    if(!prior.isEmpty()) return citation(prior.get(0),source.get("name"));
    if(db.queryForObject("SELECT COUNT(*) FROM visual_receipt WHERE job_id=?",Integer.class,jobId)>=4) Support.bad("单任务画面上限为四帧");
    String object=job.get("owner_id")+"/"+asset+"/visual/"+id+".jpg";
    blobs.put(object,new ByteArrayInputStream(bytes),bytes.length);
    // Object keys are content-addressed per job. A rollback can leave only an unreferenced object.
    db.update("INSERT INTO visual_receipt(id,job_id,owner_id,asset_id,revision,video_sha,frame_sha,time_ms,object_key,byte_size,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",id,jobId,job.get("owner_id"),asset,
        source.get("revision"),source.get("content_hash"),digest,((Number)input.get("time_ms")).longValue(),object,bytes.length,Support.now());
    return citation(db.queryForMap("SELECT * FROM visual_receipt WHERE id=?",id),source.get("name"));
  }

  public Map<String,Object> validate(String jobId, Map<String,Object> fields, Object name) {
    var rows=db.queryForList("SELECT * FROM visual_receipt WHERE id=? AND job_id=? AND asset_id=? AND revision=?",
        fields.get("frame_id"),jobId,fields.get("asset_id"),fields.get("revision"));
    if(rows.isEmpty()) Support.bad("画面引用没有本任务取证凭据");
    var row=rows.get(0);
    for(String field:List.of("video_sha","frame_sha"))
      if(!row.get(field).equals(fields.get(field))) Support.bad("画面引用校验和不一致");
    if(!(fields.get("start_ms") instanceof Number n) || n.doubleValue()!=Support.number(row,"time_ms")) Support.bad("画面引用时间不一致");
    return citation(row,name);
  }

  public Map<String,Object> owned(String owner,String id) {
    var rows=db.queryForList("SELECT * FROM visual_receipt WHERE id=? AND owner_id=?",id,owner);
    if(rows.isEmpty()) Support.missing();
    library.asset(owner,(String)rows.get(0).get("asset_id"));
    return rows.get(0);
  }

  private Map<String,Object> citation(Map<String,Object> row,Object name) {
    var out=new LinkedHashMap<String,Object>();
    out.put("frame_id",row.get("id"));out.put("asset_id",row.get("asset_id"));out.put("asset_name",name);
    out.put("revision",row.get("revision"));out.put("source","VISUAL");out.put("video_sha",row.get("video_sha"));
    out.put("frame_sha",row.get("frame_sha"));out.put("start_ms",row.get("time_ms"));out.put("end_ms",row.get("time_ms"));
    out.put("quote","画面证据（非讲者原文）");return out;
  }
}
