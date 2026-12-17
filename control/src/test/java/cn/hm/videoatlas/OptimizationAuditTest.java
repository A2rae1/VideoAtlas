package cn.hm.videoatlas;

import static org.junit.jupiter.api.Assertions.*;

import java.util.*;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.server.ResponseStatusException;

/** Diagnostic probes: assertions describe CURRENT limitations, not desired regression contracts. */
@org.springframework.boot.test.autoconfigure.actuate.observability.AutoConfigureObservability
@SpringBootTest(properties = {
  "atlas.jwt=audit-only-signing-secret-over-thirty-two-bytes",
  "atlas.internal=audit-only-internal-secret-over-thirty-two-bytes",
  "atlas.metrics=audit-only-metrics-secret-over-thirty-two-bytes",
  "spring.datasource.url=jdbc:h2:mem:optimization_audit;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1",
  "atlas.data=./target/optimization-audit", "atlas.queue=local", "atlas.storage=local",
  "atlas.redis.enabled=false"
})
class OptimizationAuditTest {
  @Autowired JdbcTemplate db;
  @Autowired LibraryService library;
  @Autowired JobService jobs;
  @Autowired MaterialRevisionService revisions;
  @Autowired EvidencePreviewService previews;
  @Autowired IndexReferences indexReferences;
  @Autowired ArtifactService artifacts;
  @Autowired Support codec;
  protected String owner, course, asset;

  @BeforeEach void freshScope() {
    db.update("UPDATE work_job SET state='CANCELLED' WHERE state IN ('QUEUED','READY','RUNNING')");
    owner = Support.id(); course = Support.id(); asset = Support.id();
    db.update("INSERT INTO atlas_user VALUES(?,?,?,?)", owner, owner+"@audit.invalid", "not-a-login", Support.now());
    db.update("INSERT INTO course VALUES(?,?,?,?)", course, owner, "isolated audit", Support.now());
    db.update("INSERT INTO asset(id,course_id,owner_id,name,kind,object_key,content_hash,state,created) VALUES(?,?,?,?,?,?,?,'UPLOADED',?)",
        asset, course, owner, "audit.srt", "SUBTITLE", "audit/not-a-real-object", "a".repeat(64), Support.now());
  }

  private String ingest() {
    return (String) jobs.submit(owner, course, asset, null, "INGEST", Map.of(), Support.id()).get("id");
  }

  @Test void visualOnlyVideoPublishesWithoutInventedTextSpans() {
    db.update("UPDATE asset SET kind='VIDEO' WHERE id=?",asset);
    String id=ingest(); jobs.ready(id,1);
    var job=jobs.claim("visual-ingest",List.of("INGEST"));
    int generation=((Number)job.get("generation")).intValue();
    artifacts.complete(id,"visual-ingest",generation,Map.of(
        "spans",List.of(),"visual_only",true,"retrieval_backend","visual-only",
        "parser_fingerprint","visual-parser","embedding_model","unused-model",
        "index_key",JobService.indexKey(id,generation)));
    assertEquals("READY",db.queryForObject("SELECT state FROM asset WHERE id=?",String.class,asset));
    assertEquals(0,db.queryForObject("SELECT COUNT(*) FROM evidence_span WHERE asset_id=?",Integer.class,asset));
    assertEquals(1,library.sourceManifest(owner,course,asset,true).size());
  }

  @Test void emptySubtitleCannotMasqueradeAsVisualOnlyVideo() {
    String id=ingest(); jobs.ready(id,1);
    var job=jobs.claim("visual-ingest",List.of("INGEST"));
    int generation=((Number)job.get("generation")).intValue();
    assertThrows(ResponseStatusException.class,()->artifacts.complete(id,"visual-ingest",generation,Map.of(
        "spans",List.of(),"visual_only",true,"retrieval_backend","visual-only",
        "parser_fingerprint","visual-parser","embedding_model","unused-model",
        "index_key",JobService.indexKey(id,generation))));
    assertNotEquals("READY",db.queryForObject("SELECT state FROM asset WHERE id=?",String.class,asset));
  }

  @Test void emptyVideoNeedsExplicitVisualOnlyContractAndActiveLease() {
    db.update("UPDATE asset SET kind='VIDEO' WHERE id=?",asset);
    String id=ingest(); jobs.ready(id,1);
    var job=jobs.claim("visual-ingest",List.of("INGEST"));
    int generation=((Number)job.get("generation")).intValue();
    var result=new LinkedHashMap<String,Object>(Map.of(
        "spans",List.of(),"retrieval_backend","visual-only",
        "parser_fingerprint","visual-parser","embedding_model","unused-model",
        "index_key",JobService.indexKey(id,generation)));
    assertThrows(ResponseStatusException.class,()->artifacts.complete(id,"visual-ingest",generation,result));
    result.put("visual_only",true); result.put("retrieval_backend","qdrant+fts");
    assertThrows(ResponseStatusException.class,()->artifacts.complete(id,"visual-ingest",generation,result));
    result.put("retrieval_backend","visual-only");jobs.cancel(owner,id);
    assertThrows(ResponseStatusException.class,()->artifacts.complete(id,"visual-ingest",generation,result));
  }

  protected void readyAsset() {
    db.update("UPDATE asset SET state='READY',index_key='audit',parser_fingerprint='audit',embedding_model='audit' WHERE id=?", asset);
    db.update("INSERT INTO asset_publication VALUES(?,1,'audit')", asset);
  }

  private void analyses(int count) {
    for(int i=0;i<count;i++) jobs.submit(owner,course,asset,null,"ANALYZE",Map.of("mode","NOTES"),Support.id());
  }

  @Test void retryAfterFiveLeaseAttemptsStartsANewClaimableRound() {
    String id=ingest();
    db.update("UPDATE work_job SET state='FAILED',attempts=5,total_attempts=5 WHERE id=?",id);
    jobs.retry(owner,id);
    var row=jobs.get(owner,id);
    jobs.ready(id,((Number)row.get("generation")).intValue());
    assertEquals(id,jobs.claim("audit-worker",List.of("INGEST")).get("id"));
    assertEquals("RUNNING",jobs.get(owner,id).get("state"));
    assertEquals(1,((Number)jobs.get(owner,id).get("attempts")).intValue());
    assertEquals(6,((Number)jobs.get(owner,id).get("total_attempts")).intValue());
    assertEquals(1,((Number)jobs.get(owner,id).get("retry_round")).intValue());
    System.out.println("FIX V-RETRY exhausted job -> new round claimed; lifetime attempts retained=6");
  }

  @Test void manualRetryHonorsEightActiveJobsLimit() {
    String id=ingest();
    db.update("UPDATE work_job SET state='FAILED' WHERE id=?",id);
    readyAsset(); analyses(8);
    assertThrows(ResponseStatusException.class,()->jobs.retry(owner,id));
    int active=db.queryForObject("SELECT COUNT(*) FROM work_job WHERE owner_id=? AND state IN ('QUEUED','READY','RUNNING')",Integer.class,owner);
    assertEquals(8,active);
    assertEquals("FAILED",jobs.get(owner,id).get("state"));
    System.out.println("FIX V-RETRY retry rejected at 8 active jobs");
  }

  @Test void correctionRollsBackWithReindexJobWhenQueueIsFull() {
    readyAsset();
    db.update("INSERT INTO evidence_span VALUES(?,1,'s1',0,3000,NULL,'original','ASR')",asset);
    analyses(8);
    assertThrows(ResponseStatusException.class,()->revisions.correct(owner,asset,1,"s1","corrected"));
    var row=library.asset(owner,asset);
    assertEquals(1,((Number)row.get("revision")).intValue());
    assertEquals("READY",row.get("state"));
    assertFalse(library.sourceManifest(owner,course,asset,true).isEmpty());
    assertEquals(0,db.queryForObject("SELECT COUNT(*) FROM work_job WHERE asset_id=? AND kind='INGEST'",Integer.class,asset));
    assertEquals(0,db.queryForObject("SELECT COUNT(*) FROM correction WHERE asset_id=?",Integer.class,asset));
    System.out.println("FIX V-REVISION full queue -> no version/correction/reindex change");
  }

  @Test void correctionAndReindexOutboxCommitTogether() {
    readyAsset();
    db.update("INSERT INTO evidence_span VALUES(?,1,'s1',0,3000,NULL,'original','ASR')",asset);
    var job=revisions.correct(owner,asset,1,"s1","corrected");
    assertEquals(2,((Number)library.asset(owner,asset).get("revision")).intValue());
    assertEquals(1,db.queryForObject("SELECT COUNT(*) FROM dispatch_outbox WHERE job_id=?",Integer.class,job.get("id")));
    assertEquals("corrected",db.queryForObject("SELECT text_body FROM correction WHERE asset_id=? AND revision=2",String.class,asset));
  }

  @Test void rebuildKeepsThePublishedRevisionAndPinsAnAlreadyAcceptedQuestion() {
    readyAsset();
    db.update("INSERT INTO evidence_span VALUES(?,1,'s1',0,3000,NULL,'original','ASR')",asset);
    String id = ingest();
    var during = library.sourceManifest(owner,course,asset,true).get(0);
    assertEquals(1, ((Number) during.get("revision")).intValue());
    assertEquals("original", library.spans(owner,asset).get(0).get("text_body"));
    assertEquals(1,previews.search(owner,asset,"original").get("revision"));
    assertEquals("published",previews.search(owner,asset,"original").get("coverage"));
    var question = jobs.submit(owner,course,asset,null,"ASK",Map.of("question","内容是什么？"),Support.id());

    jobs.ready(id,1);
    var claimed = jobs.claim("replacement-worker",List.of("INGEST"));
    int generation = ((Number) claimed.get("generation")).intValue();
    String replacementKey=JobService.indexKey(id,generation);
    assertTrue(indexReferences.retained().stream().anyMatch(r->replacementKey.equals(r.get("index_key"))));
    artifacts.complete(id,"replacement-worker",generation,Map.of(
        "spans",List.of(Map.of("id","s1","text","replacement","start_ms",0,"end_ms",3000,"source","ASR")),
        "retrieval_backend","qdrant+fts","parser_fingerprint","audit","embedding_model","audit",
        "index_key",replacementKey));

    assertEquals("replacement", library.spans(owner,asset).get(0).get("text_body"));
    assertEquals("original", library.spans(owner,asset,1).get(0).get("text_body"));
    assertEquals(2,previews.search(owner,asset,"replacement").get("revision"));
    var pinned = codec.object((String) question.get("payload"));
    assertDoesNotThrow(() -> jobs.validateSources(pinned,false));
    db.update("DELETE FROM asset WHERE id=?",asset);
    assertTrue(indexReferences.retained().stream().noneMatch(r->asset.equals(r.get("asset"))));
  }

  @Test void previewIsOwnedPartialAndFencedAfterCancellation() {
    String id=ingest();jobs.ready(id,1);
    var job=jobs.claim("preview-worker",List.of("INGEST"));
    int generation=((Number)job.get("generation")).intValue();
    var spans=List.<Map<String,Object>>of(Map.of("id","a1","text","partial transcript","start_ms",0,"end_ms",1000,"source","ASR"));
    previews.publish(id,"preview-worker",generation,spans);
    assertEquals(false,previews.get(owner,asset).get("complete"));
    assertEquals(1,((List<?>)previews.get(owner,asset).get("spans")).size());
    assertEquals("partial_transcript",previews.search(owner,asset,"TRANSCRIPT").get("coverage"));
    assertEquals(1000L,previews.search(owner,asset,"transcript").get("covered_until_ms"));
    assertEquals(1,((List<?>)previews.search(owner,asset,"transcript").get("spans")).size());
    assertTrue(((List<?>)previews.search(owner,asset,"%").get("spans")).isEmpty());
    assertTrue(library.sourceManifest(owner,course,asset,true).isEmpty());
    assertThrows(ResponseStatusException.class,()->previews.get("another-owner",asset));
    assertThrows(ResponseStatusException.class,()->previews.search("another-owner",asset,"transcript"));
    jobs.cancel(owner,id);
    assertTrue(((List<?>)previews.get(owner,asset).get("spans")).isEmpty());
    assertTrue(((List<?>)previews.search(owner,asset,"transcript").get("spans")).isEmpty());
    assertThrows(ResponseStatusException.class,()->previews.publish(id,"preview-worker",generation,spans));
  }

  protected Map<String,Object> claimAnalysis() {
    var submitted = jobs.submit(owner,course,asset,null,"ANALYZE",Map.of("mode","NOTES"),Support.id());
    jobs.ready((String) submitted.get("id"),1);
    return jobs.claim("citation-auditor",List.of("ANALYZE"));
  }

  protected void publishAnalysis(Map<String,Object> job, Map<String,Object> result) {
    artifacts.complete((String) job.get("id"),"citation-auditor",((Number) job.get("generation")).intValue(),result);
  }

  @Test void oneInvalidChapterCitationRollsBackPublication() {
    readyAsset();
    db.update("INSERT INTO evidence_span VALUES(?,1,'s1',1000,2000,NULL,'original sentence','ASR')",asset);
    db.update("INSERT INTO evidence_span VALUES(?,2,'s1',3000,4000,NULL,'second revision','ASR')",asset);
    var job = claimAnalysis();
    var valid = Map.<String,Object>of("asset_id",asset,"revision",1,"span_id","s1","quote","original");
    for (var invalid : List.of(
        Map.of("asset_id",asset,"revision",2,"span_id","s1","quote","second revision"),
        Map.of("asset_id",Support.id(),"revision",1,"span_id","s1","quote","original"),
        Map.of("asset_id",asset,"revision",1,"span_id","missing","quote","original"),
        Map.of("asset_id",asset,"revision",1,"span_id","s1","quote","wrong"))) {
      assertThrows(ResponseStatusException.class, () -> publishAnalysis(job,Map.of(
          "answer","summary [1]","citations",List.of(valid),"chapters",List.of(
              Map.of("answer","valid [1]","citations",List.of(valid)),
              Map.of("answer","invalid [1]","citations",List.of(invalid))))));
      assertEquals("RUNNING",jobs.get(owner,(String) job.get("id")).get("state"));
      assertTrue(artifacts.list(owner,course).isEmpty());
    }
  }
}
