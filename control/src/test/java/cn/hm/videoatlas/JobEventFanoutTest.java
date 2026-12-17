package cn.hm.videoatlas;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;
import java.util.*;
import java.util.concurrent.*;
import org.junit.jupiter.api.Test;

class JobEventFanoutTest {
  @Test void simultaneousReadersShareOnlyOnePosition() throws Exception {
    var jobs = mock(JobService.class);
    when(jobs.get(anyString(), anyString())).thenReturn(Map.of("state", "RUNNING"));
    var entered = new CountDownLatch(1);
    var release = new CountDownLatch(1);
    when(jobs.events("o", "j", 0)).thenAnswer(call -> {
      entered.countDown();
      assertTrue(release.await(8, TimeUnit.SECONDS));
      return List.of(Map.of("seq", 1L));
    });
    var service = new JobEvents(jobs, null);
    var pool = Executors.newFixedThreadPool(16);
    var threads = new CopyOnWriteArrayList<Thread>();
    try {
      var leader = pool.submit(() -> service.poll("o", "j", 0));
      assertTrue(entered.await(3, TimeUnit.SECONDS));
      var readers = new ArrayList<Future<JobEvents.Page>>();
      for (int i = 0; i < 15; i++) {
        readers.add(pool.submit(() -> {
          threads.add(Thread.currentThread());
          return service.poll("o", "j", 0);
        }));
      }
      org.awaitility.Awaitility.await().atMost(java.time.Duration.ofSeconds(4)).until(() ->
          threads.size() == 15 && threads.stream().allMatch(t -> t.getState() == Thread.State.WAITING));
      assertTrue(service.poll("other", "j", 0).rows().isEmpty());
      assertTrue(service.poll("o", "other", 0).rows().isEmpty());
      assertTrue(service.poll("o", "j", 1).rows().isEmpty());
      release.countDown();
      var first = leader.get(2, TimeUnit.SECONDS);
      for (var reader : readers) assertSame(first, reader.get(2, TimeUnit.SECONDS));
      verify(jobs, times(1)).events("o", "j", 0);
      verify(jobs, times(2)).get("o", "j");
      assertNotSame(first, service.poll("o", "j", 0));
      verify(jobs, times(2)).events("o", "j", 0);
    } finally {
      release.countDown();
      pool.shutdownNow();
      service.close();
    }
  }

  @Test void failedReadDoesNotPoisonRetry() throws Exception {
    var jobs = mock(JobService.class);
    when(jobs.get("o", "j")).thenThrow(new IllegalStateException()).thenReturn(Map.of("state", "FAILED"));
    var service = new JobEvents(jobs, null);
    try {
      assertThrows(IllegalStateException.class, () -> service.poll("o", "j", 0));
      assertTrue(service.poll("o", "j", 0).terminal());
    } finally { service.close(); }
  }
}
