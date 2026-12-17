package cn.hm.videoatlas;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.jwt;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.util.*;
import javax.imageio.ImageIO;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.web.server.ResponseStatusException;

@SpringBootTest(properties={"atlas.jwt=test-signing-secret-at-least-thirty-two-bytes",
    "atlas.internal=test-internal-secret-at-least-thirty-two-bytes","atlas.metrics=test-metrics-secret-at-least-thirty-two-bytes",
    "spring.datasource.url=jdbc:h2:mem:visual;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1",
    "atlas.data=./.local/visual-tests","atlas.queue=local"})
@AutoConfigureMockMvc
@org.springframework.boot.test.autoconfigure.actuate.observability.AutoConfigureObservability
class VisualEvidenceTest {
  @Autowired VisualEvidenceService visuals;
  @Autowired JdbcTemplate db;
  @Autowired AuthController auth;
  @Autowired LibraryService library;
  @Autowired JobService jobs;
  @Autowired ArtifactService artifacts;
  @Autowired BudgetService budget;
  @Autowired MockMvc http;
  String owner,asset,job,course; int generation; byte[] image;

  @BeforeEach void setup() throws Exception {
    db.update("UPDATE work_job SET state='CANCELLED' WHERE state IN ('QUEUED','READY','RUNNING')");
    var user=auth.register(new AuthController.Credentials(UUID.randomUUID()+"@test.local","A-test-password-123"));
    owner=(String)((Map<?,?>)user.get("user")).get("id");
    course=(String)library.createCourse(owner,"visual").get("id");asset=Support.id();
    db.update("INSERT INTO asset(id,owner_id,course_id,name,kind,content_hash,object_key,revision,state,created) VALUES(?,?,?,'v.mp4','VIDEO',?,?,1,'READY',?)",
        asset,owner,course,"a".repeat(64),owner+"/"+asset+"/source.mp4",Support.now());
    db.update("INSERT INTO asset_publication VALUES(?,1,'')", asset);
    var chat=library.createConversation(owner,course,"visual",asset);
    var submitted=jobs.submit(owner,course,asset,(String)chat.get("id"),"ASK",Map.of("question","画面是什么"),Support.id());
    job=(String)submitted.get("id");db.update("UPDATE work_job SET state='READY' WHERE id=?",job);
    var claimed=jobs.claim("visual-worker",List.of("ASK"));generation=((Number)claimed.get("generation")).intValue();
    var out=new ByteArrayOutputStream();ImageIO.write(new BufferedImage(10,10,BufferedImage.TYPE_INT_RGB),"jpeg",out);image=out.toByteArray();
  }

  @Test void thinkingReservationRefundsBothUnitsAfterCancellation() {
    var before=(java.math.BigDecimal)budget.summary().get("upper_cny");
    String call=budget.reserve(job,"visual-worker",generation,"deepseek-flash","thinking-high-8k");
    assertEquals(0,((java.math.BigDecimal)budget.summary().get("upper_cny")).compareTo(before.add(new java.math.BigDecimal("2"))));
    jobs.cancel(owner,job);
    assertThrows(org.springframework.web.server.ResponseStatusException.class,()->budget.reserve(job,"visual-worker",generation,"deepseek-flash","thinking-high-8k"));
    budget.settle(call,0,0,0,true,0);budget.settle(call,0,0,0,true,0);
    assertEquals(0,((java.math.BigDecimal)budget.summary().get("upper_cny")).compareTo(before));
  }

  @Test void thinkingUsageCountsReasoningInsideCompletionOnlyOnce() {
    var before=(java.math.BigDecimal)budget.summary().get("upper_cny");
    String call=budget.reserve(job,"visual-worker",generation,"deepseek-flash","thinking-high-8k");
    budget.settle(call,2000,4000,50,false,3500);
    var row=db.queryForMap("SELECT * FROM model_call WHERE id=?",call);
    assertEquals("thinking-high-8k",row.get("call_profile"));
    assertEquals(3500,((Number)row.get("reasoning_tokens")).intValue());
    assertEquals(0,((java.math.BigDecimal)row.get("upper_cny")).compareTo(new java.math.BigDecimal("0.54")));
    assertEquals(0,((java.math.BigDecimal)budget.summary().get("upper_cny")).compareTo(before.add(new java.math.BigDecimal("0.54"))));
  }

  @Test void thinkingCannotReserveWhenOnlyOneUnitRemainsAndUnknownProfileIsRejected() {
    var before=budget.summary();
    var upper=(java.math.BigDecimal)before.get("upper_cny");
    try {
      db.update("UPDATE budget_account SET cap_cny=? WHERE id=1",upper.add(java.math.BigDecimal.ONE));
      assertThrows(org.springframework.web.server.ResponseStatusException.class,()->budget.reserve(job,"visual-worker",generation,"deepseek-flash","thinking-high-8k"));
      assertThrows(org.springframework.web.server.ResponseStatusException.class,()->budget.reserve(job,"visual-worker",generation,"deepseek-flash","unbounded"));
      String call=budget.reserve(job,"visual-worker",generation,"deepseek-flash");
      budget.settle(call,0,0,0,true);
      assertEquals(0,((java.math.BigDecimal)budget.summary().get("upper_cny")).compareTo(upper));
    } finally {db.update("UPDATE budget_account SET cap_cny=? WHERE id=1",before.get("cap_cny"));}
  }

  Map<String,Object> input(long at) {
    return new LinkedHashMap<>(Map.of("asset_id",asset,"revision",1,"video_sha","a".repeat(64),"time_ms",at,
        "frame_sha",Support.hexDigest(image),"jpeg_base64",Base64.getEncoder().encodeToString(image)));
  }
  Map<String,Object> publish(long at) {return visuals.publish(job,"visual-worker",generation,input(at));}

  @Test void receiptIsIdempotentAndPixelsAreOwnerProtected() throws Exception {
    var one=publish(20000);assertEquals(one,publish(20000));
    assertEquals(1,db.queryForObject("SELECT COUNT(*) FROM visual_receipt WHERE job_id=?",Integer.class,job));
    var response=http.perform(get("/api/frames/"+one.get("frame_id")).with(jwt().jwt(j->j.subject(owner)))).andExpect(status().isOk()).andReturn();
    // StreamingResponseBody is async; ownership is checked before stream dispatch.
    if(response.getRequest().isAsyncStarted()) {
      var complete=http.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders.asyncDispatch(response)).andExpect(status().isOk()).andReturn();
      assertArrayEquals(image,complete.getResponse().getContentAsByteArray());
    }
    http.perform(get("/api/frames/"+one.get("frame_id")).with(jwt().jwt(j->j.subject("other")))).andExpect(status().isNotFound());
    http.perform(get("/api/frames/"+one.get("frame_id"))).andExpect(status().isUnauthorized());
  }

  @Test void cancellationAndOldGenerationFencePublishing() {
    jobs.cancel(owner,job);
    assertThrows(ResponseStatusException.class,()->publish(1));
    assertEquals(0,db.queryForObject("SELECT COUNT(*) FROM visual_receipt WHERE job_id=?",Integer.class,job));
  }

  @Test void unpublishedRevisionAndForgedScopeOrPixelsAreRejected() {
    var wrong=input(1);wrong.put("asset_id",Support.id());
    assertThrows(ResponseStatusException.class,()->visuals.publish(job,"visual-worker",generation,wrong));
    wrong.putAll(input(1));wrong.put("frame_sha","0".repeat(64));
    assertThrows(ResponseStatusException.class,()->visuals.publish(job,"visual-worker",generation,wrong));
    db.update("UPDATE asset SET revision=2 WHERE id=?",asset);
    db.update("DELETE FROM asset_publication WHERE asset_id=? AND revision=1", asset);
    assertThrows(ResponseStatusException.class,()->publish(1));
  }

  @Test void fourFrameBudgetIsEnforcedAndRetryDoesNotConsumeItAgain() {
    for(int i=0;i<4;i++)publish(i);
    publish(1);
    assertThrows(ResponseStatusException.class,()->publish(4));
  }

  @Test void completionUsesCanonicalReceiptAndRejectsTamperedSource() {
    var frame=publish(20);
    var fake=new LinkedHashMap<>(frame);fake.put("frame_sha","0".repeat(64));
    var result=new LinkedHashMap<String,Object>(Map.of("answer","画面[1]","answer_type","grounded","citations",List.of(fake)));
    assertThrows(ResponseStatusException.class,()->artifacts.complete(job,"visual-worker",generation,result));
    frame.put("quote","this must not become a lecturer quote");
    result.put("citations",List.of(frame));artifacts.complete(job,"visual-worker",generation,result);
    String stored=(String)jobs.get(owner,job).get("result");
    assertTrue(stored.contains("画面证据（非讲者原文）"));assertFalse(stored.contains("this must not become"));
  }

  @Test void budgetReservationFencesWrongWorkerOldGenerationAndCancellation() {
    var before=budget.summary();
    assertThrows(ResponseStatusException.class,()->budget.reserve(job,"other",generation,"deepseek-flash"));
    assertThrows(ResponseStatusException.class,()->budget.reserve(job,"visual-worker",generation-1,"deepseek-flash"));
    assertEquals(before,budget.summary());
    String call=budget.reserve(job,"visual-worker",generation,"deepseek-flash");
    jobs.cancel(owner,job);
    // A proven unsent call may settle even though its task is now cancelled.
    budget.settle(call,0,0,0,true);
    assertEquals(before.get("upper_cny"),budget.summary().get("upper_cny"));
    var after=budget.summary();
    assertThrows(ResponseStatusException.class,()->budget.reserve(job,"visual-worker",generation,"deepseek-flash"));
    assertEquals(after,budget.summary());
  }
}
