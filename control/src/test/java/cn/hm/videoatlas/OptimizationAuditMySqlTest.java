package cn.hm.videoatlas;

import static org.junit.jupiter.api.Assertions.*;

import java.util.*;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.transaction.support.TransactionTemplate;

@EnabledIfEnvironmentVariable(named="OPTIMIZATION_AUDIT_REAL",matches="true")
class OptimizationAuditMySqlTest extends OptimizationAuditTest {
  @Autowired TransactionTemplate tx;
  @DynamicPropertySource static void database(DynamicPropertyRegistry p) {
    p.add("spring.datasource.url",()->"jdbc:mysql://127.0.0.1:13416/video_audit?connectionTimeZone=UTC&forceConnectionTimeZoneToSession=true");
    p.add("spring.datasource.driver-class-name",()->"com.mysql.cj.jdbc.Driver");
    p.add("spring.datasource.username",()->"audit");
    p.add("spring.datasource.password",()->"audit-disposable-only");
  }

  private long selects() {
    return Long.parseLong(db.queryForMap("SHOW SESSION STATUS LIKE 'Com_select'").get("Value").toString());
  }

  private long inserts() {
    return Long.parseLong(db.queryForMap("SHOW SESSION STATUS LIKE 'Com_insert'").get("Value").toString());
  }

  @Test void publishingLongVideoBatchesEvidenceInserts() {
    var submitted=jobs.submit(owner,course,asset,null,"INGEST",Map.of(),Support.id());
    String id=(String)submitted.get("id");
    jobs.ready(id,1);
    var job=jobs.claim("ingest-auditor",List.of("INGEST"));
    int generation=((Number)job.get("generation")).intValue();
    var spans=new ArrayList<Map<String,Object>>();
    for(int i=0;i<817;i++) {
      spans.add(Map.of("id","s"+i,"text","test span "+i,"start_ms",i*1000,"end_ms",(i+1)*1000,"source","ASR"));
    }
    var result=Map.<String,Object>of("parser_fingerprint","audit","embedding_model","audit",
        "index_key",job.get("index_key"),"spans",spans);
    var invalid=new ArrayList<>(spans);
    invalid.set(816,spans.get(0));
    var invalidResult=new HashMap<>(result);
    invalidResult.put("spans",invalid);
    assertThrows(org.springframework.dao.DuplicateKeyException.class,()->artifacts.complete(
        id,"ingest-auditor",generation,invalidResult));
    assertEquals(0,db.queryForObject("SELECT COUNT(*) FROM evidence_span WHERE asset_id=?",Integer.class,asset));
    assertEquals("RUNNING",jobs.get(owner,id).get("state"));
    long used=tx.execute(status->{
      var before=inserts();
      artifacts.complete(id,"ingest-auditor",generation,result);
      return inserts()-before;
    });
    assertEquals(817,library.spans(owner,asset).size());
    assertEquals("READY",library.asset(owner,asset).get("state"));
    System.out.println("R4 INGEST spans=817 transaction_insert_statements="+used);
    assertTrue(used<=8,"expected seven span batches and one completion event, got "+used);
  }

  @Test void replayingCheckpointBatchesPreviewUpserts() {
    var submitted=jobs.submit(owner,course,asset,null,"INGEST",Map.of(),Support.id());
    String id=(String)submitted.get("id");
    jobs.ready(id,1);
    var job=jobs.claim("preview-auditor",List.of("INGEST"));
    int generation=((Number)job.get("generation")).intValue();
    var spans=new ArrayList<Map<String,Object>>();
    for(int i=0;i<200;i++) {
      spans.add(Map.of("id","s"+i,"text","checkpoint "+i,"start_ms",i*1000,"end_ms",(i+1)*1000));
    }
    long used=tx.execute(status->{
      var before=inserts();
      previews.publish(id,"preview-auditor",generation,spans);
      return inserts()-before;
    });
    previews.publish(id,"preview-auditor",generation,List.of(Map.of(
        "id","s199","text","updated checkpoint","start_ms",199050,"end_ms",200000)));
    assertEquals(200,((List<?>)previews.get(owner,asset).get("spans")).size());
    assertEquals("updated checkpoint",db.queryForObject(
        "SELECT text_body FROM processing_preview WHERE job_id=? AND span_id='s199'",String.class,id));
    System.out.println("R4 PREVIEW spans=200 inserts="+used);
    assertEquals(1,used);
  }

  @Test void publishingThirtyFourChaptersBatchesEvidenceReads() {
    readyAsset();
    var citations=new ArrayList<Map<String,Object>>();
    for(int i=0;i<170;i++) {
      db.update("INSERT INTO evidence_span VALUES(?,1,?,?,?,NULL,?,'ASR')",asset,"s"+i,i*1000,(i+1)*1000,"source "+i);
      citations.add(Map.of("asset_id",asset,"revision",1,"span_id","s"+i,"quote","source "+i,"start_ms",-1));
    }
    var chapters=new ArrayList<Map<String,Object>>();
    for(int i=0;i<34;i++) {
      var chapter=new ArrayList<>(citations.subList(i*5,i*5+5));
      chapter.addAll(citations.subList(0,3));
      chapters.add(Map.of("answer","chapter "+i,"citations",chapter));
    }
    var job=claimAnalysis();
    long used=tx.execute(status->{
      var before=selects();
      publishAnalysis(job,Map.of("answer","overview","citations",citations.subList(0,8),"chapters",chapters));
      return selects()-before;
    });
    var saved=codec.object((String) artifacts.list(owner,course).get(0).get("body"));
    assertEquals(34,((List<?>)saved.get("chapters")).size());
    var first=(Map<?,?>)((List<?>)saved.get("citations")).get(0);
    assertEquals(0,((Number)first.get("start_ms")).intValue());
    assertEquals("audit.srt",first.get("asset_name"));
    System.out.println("R3 ARTIFACT chapters=34 citation_entries=280 unique_spans=170 transaction_selects="+used);
    assertTrue(used<=8,"expected a bounded number of SELECTs, got "+used);
  }
}
