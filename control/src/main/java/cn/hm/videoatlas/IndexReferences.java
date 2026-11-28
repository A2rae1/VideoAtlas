package cn.hm.videoatlas;

import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;

/** Keep every published generation and every currently executing ingestion, including history. */
@Service
public class IndexReferences {
  private final JdbcTemplate db;
  private final Support codec;
  public IndexReferences(JdbcTemplate db,Support codec){this.db=db;this.codec=codec;}

  @SuppressWarnings("unchecked")
  public List<Map<String,Object>> retained() {
    var references=new ArrayList<Map<String,Object>>();
    for(var asset:db.queryForList("SELECT owner_id,id,revision,index_key FROM asset WHERE index_key IS NOT NULL"))
      references.add(Map.of("owner",asset.get("owner_id"),"asset",asset.get("id"),"revision",asset.get("revision"),"index_key",asset.get("index_key")));
    for(var job:db.queryForList("SELECT id,owner_id,generation,state,payload,result FROM work_job WHERE kind='INGEST' AND state IN ('RUNNING','SUCCEEDED')")) {
      var payload=codec.object((String)job.get("payload"));
      var source=((List<Map<String,Object>>)payload.get("sources")).get(0);
      String key="SUCCEEDED".equals(job.get("state"))
          ? (String)codec.object((String)job.get("result")).get("index_key")
          : JobService.indexKey((String)job.get("id"),((Number)job.get("generation")).intValue());
      if(key!=null)references.add(Map.of("owner",job.get("owner_id"),"asset",source.get("id"),"revision",source.get("revision"),"index_key",key));
    }
    return references;
  }
}
