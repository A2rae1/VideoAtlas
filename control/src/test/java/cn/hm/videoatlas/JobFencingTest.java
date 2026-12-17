package cn.hm.videoatlas;

import static org.junit.jupiter.api.Assertions.*;

import java.util.*;
import java.util.concurrent.*;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.server.ResponseStatusException;

/** Qualify and write under the same row lock, including token-only events. */
class JobFencingTest extends OptimizationAuditTest {
  @Autowired TransactionTemplate transaction;
  @Autowired BudgetService budget;

  @Test void takeoverAndCancellationFenceNewChargesButAllowLateSettlement() {
    var original = running();
    String id = (String) original.get("id");
    int generation = ((Number) original.get("generation")).intValue();
    String call = budget.reserve(id, "fencing-worker", generation, "deepseek-flash");
    db.update("UPDATE work_job SET lease_until=? WHERE id=?", Support.now() - 1, id);
    var next = jobs.claim("replacement", List.of("INGEST"));
    assertEquals(id, next.get("id"));
    assertThrows(ResponseStatusException.class,
        () -> budget.reserve(id, "fencing-worker", generation, "deepseek-flash"));
    jobs.cancel(owner, id);
    int current = ((Number) next.get("generation")).intValue();
    assertThrows(ResponseStatusException.class,
        () -> budget.reserve(id, "replacement", current, "deepseek-flash"));
    budget.settle(call, 1000, 100, 500, false);
    var settled = db.queryForMap("SELECT upper_cny FROM budget_account WHERE id=1");
    budget.settle(call, 1000, 100, 500, false);
    assertEquals(settled, db.queryForMap("SELECT upper_cny FROM budget_account WHERE id=1"));
    assertEquals(1, db.queryForObject(
        "SELECT COUNT(*) FROM model_call WHERE job_id=?", Integer.class, id));
    assertEquals("CANCELLED", jobs.get(owner, id).get("state"));
    assertEquals(1, db.queryForObject(
        "SELECT COUNT(*) FROM model_call WHERE job_id=? AND state='SETTLED' AND prompt_tokens=1000 AND completion_tokens=100",
        Integer.class, id));
  }

  private Map<String, Object> running() {
    var job = jobs.submit(owner, course, asset, null, "INGEST", Map.of(), Support.id());
    jobs.ready((String) job.get("id"), 1);
    return jobs.claim("fencing-worker", List.of("INGEST"));
  }

  @Test void backgroundSaturationRetainsTwoBoundedInteractiveSlots() {
    readyAsset();
    for (int i = 0; i < 8; i++)
      jobs.submit(owner, course, asset, null, "ANALYZE", Map.of(), Support.id());
    assertThrows(ResponseStatusException.class,
        () -> jobs.submit(owner, course, asset, null, "ANALYZE", Map.of(), Support.id()));
    for (int i = 0; i < 2; i++)
      jobs.submit(owner, course, asset, null, "ASK", Map.of("question", "Q" + i), Support.id());
    assertThrows(ResponseStatusException.class,
        () -> jobs.submit(owner, course, asset, null, "ASK", Map.of("question", "overflow"), Support.id()));
    assertEquals(10, db.queryForObject(
        "SELECT COUNT(*) FROM work_job WHERE owner_id=? AND state IN ('QUEUED','READY','RUNNING')",
        Integer.class, owner));
  }

  @Test void deadlineIncludesQueuedTimeAndRetryStartsANewRound() {
    var job = jobs.submit(owner, course, asset, null, "INGEST", Map.of(), Support.id());
    String id = (String) job.get("id");
    db.update("UPDATE work_job SET deadline_at=? WHERE id=?", Support.now() - 1, id);
    jobs.ready(id, 1);
    assertTrue(jobs.claim("deadline-worker", List.of("INGEST")).isEmpty());
    jobs.expireJobs();
    jobs.expireJobs();
    assertEquals("TASK_DEADLINE", jobs.get(owner, id).get("error_code"));
    assertEquals(1, db.queryForObject(
        "SELECT COUNT(*) FROM job_event WHERE job_id=? AND event_key='expired'", Integer.class, id));
    var retry = jobs.retry(owner, id);
    assertTrue(((Number) retry.get("deadline_at")).longValue() > Support.now());
    assertEquals(1, ((Number) retry.get("retry_round")).intValue());
  }

  @Test void exhaustedLeaseWritesExactlyOneTerminalEventAndFencesProgress() {
    var job = running();
    String id = (String) job.get("id");
    int generation = ((Number) job.get("generation")).intValue();
    db.update("UPDATE work_job SET attempts=5,lease_until=? WHERE id=?", Support.now() - 1, id);
    jobs.expireJobs();
    jobs.expireJobs();
    assertEquals("RETRY_LIMIT", jobs.get(owner, id).get("error_code"));
    assertEquals(1, db.queryForObject(
        "SELECT COUNT(*) FROM job_event WHERE job_id=? AND event_key='expired'", Integer.class, id));
    assertFalse(jobs.heartbeat(id, "fencing-worker", generation));
    assertThrows(ResponseStatusException.class, () -> jobs.progress(
        id, "fencing-worker", generation, "late", "token", Map.of("text", "stale")));
  }

  @Test void expiredDeadlineFencesPublicationEvenBeforeTheSweeperRuns() {
    var job = running();
    String id = (String) job.get("id");
    int generation = ((Number) job.get("generation")).intValue();
    db.update("UPDATE work_job SET deadline_at=? WHERE id=?", Support.now() - 1, id);
    assertFalse(jobs.heartbeat(id, "fencing-worker", generation));
    assertThrows(ResponseStatusException.class, () -> jobs.progress(
        id, "fencing-worker", generation, "expired", "token", Map.of("text", "expired")));
    var failure = assertThrows(ResponseStatusException.class,
        () -> artifacts.complete(id, "fencing-worker", generation, Map.of()));
    assertEquals(409, failure.getStatusCode().value());
    assertEquals(0, db.queryForObject(
        "SELECT COUNT(*) FROM asset_publication WHERE asset_id=?", Integer.class, asset));
    jobs.expireJobs();
    assertEquals("TASK_DEADLINE", jobs.get(owner, id).get("error_code"));
  }

  @Test void cancellationAndTokenEventCannotCrossTheQualificationBoundary() throws Exception {
    var job = running();
    String id = (String) job.get("id");
    int generation = ((Number) job.get("generation")).intValue();
    var locked = new CountDownLatch(1);
    var release = new CountDownLatch(1);
    var executor = Executors.newFixedThreadPool(2);
    try {
      var cancel = executor.submit(() -> transaction.executeWithoutResult(status -> {
        db.queryForMap("SELECT id FROM work_job WHERE id=? FOR UPDATE", id);
        jobs.cancel(owner, id);
        locked.countDown();
        try {
          assertTrue(release.await(5, TimeUnit.SECONDS));
        } catch (InterruptedException error) {
          Thread.currentThread().interrupt();
          throw new IllegalStateException(error);
        }
      }));
      assertTrue(locked.await(3, TimeUnit.SECONDS));
      var entered = new CountDownLatch(1);
      var progress = executor.submit(() -> {
        entered.countDown();
        return assertThrows(ResponseStatusException.class, () -> jobs.progress(
            id, "fencing-worker", generation, "late-token", "token", Map.of("text", "stale")));
      });
      assertTrue(entered.await(1, TimeUnit.SECONDS));
      // An MVCC qualification followed by an unconditional INSERT completes here
      // before cancellation commits. A locking qualification must wait instead.
      Thread.sleep(200);
      boolean waitedForCancellation = !progress.isDone();
      release.countDown();
      cancel.get(4, TimeUnit.SECONDS);
      assertEquals(409, progress.get(4, TimeUnit.SECONDS).getStatusCode().value());
      assertTrue(waitedForCancellation);
      assertEquals(0, db.queryForObject(
          "SELECT COUNT(*) FROM job_event WHERE job_id=? AND event_key='late-token'", Integer.class, id));
      assertEquals("CANCELLED", jobs.get(owner, id).get("state"));
    } finally {
      release.countDown();
      executor.shutdownNow();
    }
  }
}
