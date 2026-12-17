package cn.hm.videoatlas;

import jakarta.annotation.PreDestroy;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

@Component
public class JobEvents {
  private final JobService jobs;
  private final Support codec;
  private static final int MAX_STREAMS = 48;
  // A blocking socket write belongs to one admitted stream, never the shared
  // two-thread polling lane. Admission bounds both tasks and platform threads.
  private final ScheduledThreadPoolExecutor scheduler = new ScheduledThreadPoolExecutor(MAX_STREAMS);
  private final Semaphore slots = new Semaphore(MAX_STREAMS);
  private record Position(String owner, String job, long after) {}
  record Page(boolean terminal, java.util.List<java.util.Map<String,Object>> rows) {}
  private final ConcurrentMap<Position, CompletableFuture<Page>> reads = new ConcurrentHashMap<>();

  Page poll(String owner, String id, long after) throws InterruptedException, ExecutionException {
    var key = new Position(owner, id, after);
    var pending = new CompletableFuture<Page>();
    var existing = reads.putIfAbsent(key, pending);
    if (existing != null) return existing.get();
    try {
      // Terminal state and its last event commit together. Always read state first.
      var state = jobs.get(owner, id).get("state");
      var rows = jobs.events(owner, id, after);
      var page = new Page(java.util.Set.of("SUCCEEDED", "FAILED", "CANCELLED").contains(state), rows);
      pending.complete(page);
      return page;
    } catch (RuntimeException | Error failure) {
      pending.completeExceptionally(failure);
      throw failure;
    } finally {
      reads.remove(key, pending);
    }
  }

  public JobEvents(JobService jobs, Support codec) {
    this.jobs = jobs;
    this.codec = codec;
    scheduler.setRemoveOnCancelPolicy(true);
  }

  public SseEmitter open(String owner, String id, long after) {
    jobs.get(owner, id);
    if (!slots.tryAcquire())
      throw new ResponseStatusException(HttpStatus.TOO_MANY_REQUESTS, "进度连接过多");
    var stream = createEmitter();
    var cursor = new AtomicLong(after);
    var session = new Session();
    stream.onCompletion(session::stop);
    stream.onTimeout(() -> { session.stop(); stream.complete(); });
    stream.onError(e -> session.stop());
    var future = scheduler.scheduleWithFixedDelay(
            () -> {
              if (!session.begin()) return;
              try {
                var page = poll(owner, id, cursor.get());
                var batch = page.rows();
                for (var row : batch) {
                  var body = new java.util.LinkedHashMap<>(codec.object((String) row.get("body")));
                  body.put("generation", row.get("generation"));
                  stream.send(
                      SseEmitter.event()
                          .id(String.valueOf(row.get("seq")))
                          .name((String) row.get("kind"))
                          .data(body));
                  cursor.set(((Number) row.get("seq")).longValue());
                }
                if (page.terminal() && batch.size() < JobService.EVENT_PAGE_SIZE) {
                  session.stop();
                  stream.complete();
                }
              } catch (java.io.IOException e) {
                // Servlet/Spring handles the failed socket's async error dispatch.
                // Our responsibility is stopping polls and retaining admission
                // until this writer leaves, not completing the response twice.
                session.stop();
              } catch (Exception e) {
                session.stop();
                stream.completeWithError(e);
              } finally {
                session.end();
              }
            },
            50,
            450,
            TimeUnit.MILLISECONDS);
    session.attach(future);
    return stream;
  }

  SseEmitter createEmitter() { return new SseEmitter(25000L); }

  private final class Session {
    private boolean active = true, running, released;
    private ScheduledFuture<?> future;
    synchronized boolean begin() {
      if (!active) return false;
      running = true;
      return true;
    }
    synchronized void attach(ScheduledFuture<?> task) {
      future = task;
      if (!active) task.cancel(false);
    }
    synchronized void stop() {
      active = false;
      if (future != null) future.cancel(false);
      releaseIfIdle();
    }
    synchronized void end() { running = false; releaseIfIdle(); }
    private void releaseIfIdle() {
      // A timeout/error callback can run while send is still blocked. Retain
      // admission until that physical writer exits; do not oversubscribe threads.
      if (!active && !running && !released) { released = true; slots.release(); }
    }
  }

  @PreDestroy
  public void close() {
    scheduler.shutdownNow();
  }
}
