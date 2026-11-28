package cn.hm.videoatlas;

import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.jwt;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.io.ByteArrayInputStream;
import java.util.*;
import java.util.concurrent.*;
import org.junit.jupiter.api.*;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.actuate.observability.AutoConfigureObservability;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.web.server.ResponseStatusException;

@SpringBootTest(
    properties = {
      "atlas.jwt=test-signing-secret-at-least-thirty-two-bytes",
      "atlas.internal=test-internal-secret-at-least-thirty-two-bytes",
      "atlas.metrics=test-metrics-secret-at-least-thirty-two-bytes",
      "spring.datasource.url=jdbc:h2:mem:atlas;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1",
      "atlas.data=./.local/tests",
      "atlas.queue=local"
    })
@AutoConfigureMockMvc
@AutoConfigureObservability
class WorkflowTest {
  @Autowired MockMvc http;
  @Autowired AuthController auth;
  @Autowired LibraryService library;
  @Autowired UploadService uploads;
  @Autowired JobService jobs;
  @Autowired ArtifactService artifacts;
  @Autowired BudgetService budget;
  @Autowired JdbcTemplate db;
  private String owner, course;

  @BeforeEach
  void owner() {
    db.update("UPDATE work_job SET state='CANCELLED' WHERE state IN ('QUEUED','READY','RUNNING')");
    var result =
        auth.register(
            new AuthController.Credentials(
                UUID.randomUUID() + "@test.local", "A-test-password-123"));
    owner = (String) ((Map<?, ?>) result.get("user")).get("id");
    course = (String) library.createCourse(owner, "课程").get("id");
  }

  private String uploaded() throws Exception {
    byte[] data =
        "1\n00:00:00,000 --> 00:00:03,000\n缓存未命中时读取数据库\n"
            .getBytes(java.nio.charset.StandardCharsets.UTF_8);
    var upload =
        uploads.create(
            owner,
            new UploadService.Request(
                course, "lesson.srt", "SUBTITLE", data.length, 1, Support.hexDigest(data)));
    String id = (String) upload.get("id");
    uploads.part(
        owner, id, 0, Support.hexDigest(data), new ByteArrayInputStream(data), data.length);
    return (String) uploads.complete(owner, id).get("id");
  }

  private Map<String, Object> startedIngest(String asset, String key) {
    var job = jobs.submit(owner, course, asset, null, "INGEST", Map.of(), key);
    jobs.ready((String) job.get("id"), 1);
    return jobs.claim("test-worker");
  }

  private void done(Map<String, Object> job) {
    artifacts.complete(
        (String) job.get("id"),
        "test-worker",
        ((Number) job.get("generation")).intValue(),
        Map.of(
            "index_key",
            job.get("index_key"),
            "parser_fingerprint",
            "test-parser",
            "embedding_model",
            "test-embedding",
            "spans",
            List.of(
                Map.of(
                    "id",
                    "s1",
                    "text",
                    "缓存未命中时读取数据库",
                    "start_ms",
                    0,
                    "end_ms",
                    3000,
                    "source",
                    "ASR"))));
  }

  @Test
  void uploadResumeAndHash() throws Exception {
    byte[] data = "video".getBytes();
    var session =
        uploads.create(
            owner,
            new UploadService.Request(course, "x.mp4", "VIDEO", 5, 1, Support.hexDigest(data)));
    String id = (String) session.get("id");
    assertThrows(
        ResponseStatusException.class,
        () -> uploads.part(owner, id, 0, "0".repeat(64), new ByteArrayInputStream(data), 5));
    uploads.part(owner, id, 0, Support.hexDigest(data), new ByteArrayInputStream(data), 5);
    uploads.part(owner, id, 0, Support.hexDigest(data), new ByteArrayInputStream(data), 5);
    assertEquals(1, ((List<?>) uploads.status(owner, id).get("parts")).size());
    assertEquals(uploads.complete(owner, id).get("id"), uploads.complete(owner, id).get("id"));
  }

  @Test
  void reprocessPublishesNewRevisionAndRetainsHistoricalEvidence() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "first-parse"));
    var second = startedIngest(asset, "second-parse");
    assertEquals(2, ((Number) library.asset(owner, asset).get("revision")).intValue());
    assertEquals("UPLOADED", library.asset(owner, asset).get("state"));
    assertThrows(
        ResponseStatusException.class,
        () -> jobs.submit(owner, course, asset, null, "INGEST", Map.of(), "third-parse"));
    var replay = jobs.submit(owner, course, asset, null, "INGEST", Map.of(), "second-parse");
    assertEquals(second.get("id"), replay.get("id"));
    assertEquals(2, ((Number) library.asset(owner, asset).get("revision")).intValue());
    done(second);
    assertEquals(1, library.spans(owner, asset, 1).size());
    assertEquals(1, library.spans(owner, asset, 2).size());
    assertEquals(second.get("index_key"), library.asset(owner, asset).get("index_key"));
    jobs.submit(owner, course, asset, null, "INGEST", Map.of(), "second-parse");
    assertEquals(2, ((Number) library.asset(owner, asset).get("revision")).intValue());
    assertThrows(ResponseStatusException.class, () -> library.spans("other", asset, 1));
    assertThrows(ResponseStatusException.class, () -> library.spans(owner, asset, 3));
  }

  @Test
  void generationMustMatchIndexPublicationAndRetryCannotCompete() throws Exception {
    String asset = uploaded();
    var first = startedIngest(asset, "first");
    assertThrows(
        ResponseStatusException.class,
        () ->
            artifacts.complete(
                (String) first.get("id"),
                "test-worker",
                ((Number) first.get("generation")).intValue(),
                Map.of("index_key", "wrong", "spans", List.of())));
    jobs.cancel(owner, (String) first.get("id"));
    var second = startedIngest(asset, "second");
    assertNotEquals(first.get("index_key"), second.get("index_key"));
    assertThrows(ResponseStatusException.class, () -> jobs.retry(owner, (String) first.get("id")));
    done(second);
  }

  @Test
  void correctionCarriesItsParserBinding() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "parse"));
    library.correct(owner, asset, 1, "s1", "人工核对的字幕");
    var job = startedIngest(asset, "corrected");
    assertEquals(
        "test-parser",
        db.queryForMap("SELECT * FROM correction WHERE asset_id=? AND revision=2", asset)
            .get("parser_fingerprint"));
    done(job);
    var third = startedIngest(asset, "reparse");
    assertEquals(3, ((Number) library.asset(owner, asset).get("revision")).intValue());
    assertEquals(
        "test-parser",
        db.queryForMap("SELECT * FROM correction WHERE asset_id=? AND revision=3", asset)
            .get("parser_fingerprint"));
    done(third);
  }

  @Test
  void cancelledReparseCanResumeWhileAssetIsNotReady() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "first"));
    var second = startedIngest(asset, "second");
    jobs.cancel(owner, (String) second.get("id"));
    var retried = jobs.retry(owner, (String) second.get("id"));
    jobs.ready((String) retried.get("id"), ((Number) retried.get("generation")).intValue());
    var claimed = jobs.claim("test-worker");
    assertNotEquals(second.get("index_key"), claimed.get("index_key"));
    done(claimed);
    assertEquals("READY", library.asset(owner, asset).get("state"));
    assertEquals(2, ((Number) library.asset(owner, asset).get("revision")).intValue());
  }

  @Test
  void ownerCannotReadAnotherLibrary() {
    assertThrows(ResponseStatusException.class, () -> library.course("stranger", course));
  }

  @Test
  void cancelledLeaseCannotPublish() throws Exception {
    var job = startedIngest(uploaded(), "cancel");
    jobs.cancel(owner, (String) job.get("id"));
    assertFalse(
        jobs.heartbeat(
            (String) job.get("id"), "test-worker", ((Number) job.get("generation")).intValue()));
    assertThrows(ResponseStatusException.class, () -> done(job));
  }

  @Test
  void changedSourceRejectsStaleAnswer() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "ingest"));
    var job =
        jobs.submit(
            owner,
            course,
            asset,
            null,
            "ANALYZE",
            Map.of("mode", "NOTES", "question", "解释缓存"),
            "analysis");
    jobs.ready((String) job.get("id"), 1);
    var claimed = jobs.claim("test-worker");
    library.correct(owner, asset, 1, "s1", "先读缓存，未命中后读数据库");
    assertThrows(
        ResponseStatusException.class,
        () ->
            artifacts.complete(
                (String) claimed.get("id"),
                "test-worker",
                ((Number) claimed.get("generation")).intValue(),
                Map.of("title", "旧结果")));
    assertEquals(0, artifacts.list(owner, course).size());
  }

  @Test
  void replayDoesNotAppendAnotherUserMessage() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "ready"));
    String chat = (String) library.createConversation(owner, course, "答疑", null).get("id");
    var first =
        jobs.submit(owner, course, null, chat, "ASK", Map.of("question", "为什么"), "ask-once");
    var again =
        jobs.submit(owner, course, null, chat, "ASK", Map.of("question", "为什么"), "ask-once");
    assertEquals(first.get("id"), again.get("id"));
    assertEquals(1, library.messages(owner, chat).size());
    assertThrows(
        ResponseStatusException.class,
        () ->
            jobs.submit(owner, course, null, chat, "ASK", Map.of("question", "其他问题"), "ask-once"));
  }

  @Test
  void competingWorkersOnlyOneClaims() throws Exception {
    var job = jobs.submit(owner, course, uploaded(), null, "INGEST", Map.of(), "one-claim");
    jobs.ready((String) job.get("id"), 1);
    var executor = Executors.newFixedThreadPool(2);
    try {
      var start = new CountDownLatch(1);
      var a =
          executor.submit(
              () -> {
                start.await();
                return jobs.claim("worker-a");
              });
      var b =
          executor.submit(
              () -> {
                start.await();
                return jobs.claim("worker-b");
              });
      start.countDown();
      int claims = (a.get().isEmpty() ? 0 : 1) + (b.get().isEmpty() ? 0 : 1);
      assertEquals(1, claims);
    } finally {
      executor.shutdownNow();
    }
  }

  @Test
  void budgetSettlementIsIdempotent() throws Exception {
    var running = startedIngest(uploaded(), "budget-idempotency");
    String call = budget.reserve((String)running.get("id"), "test-worker", ((Number)running.get("generation")).intValue(), "deepseek-flash");
    budget.settle(call, 1000, 100, 500, false);
    var one = budget.summary();
    budget.settle(call, 1000, 100, 500, false);
    assertEquals(one, budget.summary());
  }

  @Test
  void forgedOrCrossVersionCitationCannotPublish() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "citation-ingest"));
    var job =
        jobs.submit(
            owner,
            course,
            asset,
            null,
            "ANALYZE",
            Map.of("mode", "NOTES", "question", "缓存"),
            "citation-analysis");
    jobs.ready((String) job.get("id"), 1);
    var claimed = jobs.claim("test-worker");
    var citation =
        new LinkedHashMap<String, Object>(
            Map.of("asset_id", asset, "span_id", "s1", "revision", 1, "quote", "原文并没有这句话"));
    var result = Map.<String, Object>of("answer", "答案", "citations", List.of(citation));
    assertThrows(
        ResponseStatusException.class,
        () ->
            artifacts.complete(
                (String) claimed.get("id"),
                "test-worker",
                ((Number) claimed.get("generation")).intValue(),
                result));
    assertEquals(0, artifacts.list(owner, course).size());
    citation.put("quote", "读取数据库");
    citation.put("revision", 99);
    assertThrows(
        ResponseStatusException.class,
        () ->
            artifacts.complete(
                (String) claimed.get("id"),
                "test-worker",
                ((Number) claimed.get("generation")).intValue(),
                result));
  }

  @Test
  void savedMaterialsPreserveCitationsAndRevisionHistory() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "notes-ingest"));
    var job =
        jobs.submit(
            owner,
            course,
            asset,
            null,
            "ANALYZE",
            Map.of("mode", "NOTES", "question", "缓存"),
            "notes-analysis");
    jobs.ready((String) job.get("id"), 1);
    var claimed = jobs.claim("test-worker");
    artifacts.complete(
        (String) claimed.get("id"),
        "test-worker",
        ((Number) claimed.get("generation")).intValue(),
        Map.of(
            "answer",
            "缓存未命中时读取数据库[1]",
            "markdown",
            "笔记",
            "citations",
            List.of(Map.of("asset_id", asset, "span_id", "s1", "revision", 1, "quote", "读取数据库"))));
    var saved = artifacts.list(owner, course).get(0);
    String id = (String) saved.get("id");
    artifacts.edit(owner, id, 1, "我修改过的笔记");
    assertTrue(((String) artifacts.get(owner, id).get("body")).contains("citations"));
    assertEquals(2, artifacts.revisions(owner, id).size());
    assertThrows(ResponseStatusException.class, () -> artifacts.edit(owner, id, 1, "过期写入"));
  }

  @Test
  void multibytePasswordOverBcryptLimitIsBadRequest() {
    assertThrows(
        ResponseStatusException.class,
        () ->
            auth.register(
                new AuthController.Credentials(UUID.randomUUID() + "@test.local", "密".repeat(30))));
  }

  @Test
  void loginPageIsPublicButPrivateApiAndInternalControlsAreNot() throws Exception {
    http.perform(get("/index.html")).andExpect(status().isOk());
    http.perform(get("/app.js")).andExpect(status().isOk());
    http.perform(get("/api/courses")).andExpect(status().isUnauthorized());
    http.perform(get("/actuator/prometheus")).andExpect(status().isUnauthorized());
    http.perform(
            post("/internal/claim")
                .contentType("application/json")
                .content("{\"worker\":\"unknown\"}"))
        .andExpect(status().isUnauthorized());
  }

  @Test
  void modelLaneCanClaimWhileAnEarlierMediaJobWaits() throws Exception {
    String asset = uploaded();
    done(startedIngest(asset, "lane-ready"));
    var media = jobs.submit(owner, course, uploaded(), null, "INGEST", Map.of(), "lane-media");
    jobs.ready((String) media.get("id"), 1);
    var model =
        jobs.submit(
            owner,
            course,
            asset,
            null,
            "ANALYZE",
            Map.of("mode", "NOTES", "question", "缓存"),
            "lane-model");
    jobs.ready((String) model.get("id"), 1);
    assertEquals(
        model.get("id"), jobs.claim("model-lane", List.of("ASK", "ANALYZE", "GRADE")).get("id"));
    assertEquals(media.get("id"), jobs.claim("media-lane", List.of("INGEST")).get("id"));
    assertThrows(
        ResponseStatusException.class, () -> jobs.claim("bad-lane", List.of("EXECUTE_SHELL")));
  }

  @Test
  void metricsIdentityHasNoWorkerControlPrivileges() throws Exception {
    http.perform(
            get("/internal/metrics")
                .header("Authorization", "Bearer test-metrics-secret-at-least-thirty-two-bytes"))
        .andExpect(status().isOk());
    http.perform(get("/internal/metrics")).andExpect(status().isUnauthorized());
    http.perform(
            post("/internal/claim")
                .header("X-Atlas-Internal", "test-metrics-secret-at-least-thirty-two-bytes")
                .contentType("application/json")
                .content("{\"worker\":\"denied\"}"))
        .andExpect(status().isUnauthorized());
  }

  @Test
  void mcpDiscoveryAndOriginAndOwnerBoundary() throws Exception {
    var identity = jwt().jwt(j -> j.subject(owner));
    http.perform(
            post("/api/mcp")
                .with(identity)
                .contentType("application/json")
                .content("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{}}"))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.result.protocolVersion").value("2025-06-18"));
    String request = "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\"}";
    http.perform(
            post("/api/mcp")
                .with(identity)
                .header("MCP-Protocol-Version", "2025-06-18")
                .contentType("application/json")
                .content(request))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.result.tools.length()").value(4));
    http.perform(
            post("/api/mcp")
                .with(identity)
                .header("Origin", "https://untrusted.example")
                .contentType("application/json")
                .content(request))
        .andExpect(status().isForbidden());
    http.perform(
            post("/api/mcp")
                .with(identity)
                .header("MCP-Protocol-Version", "2025-06-18")
                .contentType("application/json")
                .content(
                    "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"read_transcript\",\"arguments\":{\"assetId\":\"not-owned\"}}}"))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.result.isError").value(true));
  }
}
