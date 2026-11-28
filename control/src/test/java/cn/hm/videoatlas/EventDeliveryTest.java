package cn.hm.videoatlas;

import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

class EventDeliveryTest {
  static class SlowEmitter extends org.springframework.web.servlet.mvc.method.annotation.SseEmitter {
    final java.util.concurrent.CountDownLatch entered, release;
    Runnable timeoutCallback;
    SlowEmitter(java.util.concurrent.CountDownLatch entered, java.util.concurrent.CountDownLatch release) { this.entered=entered;this.release=release; }
    @Override public void send(SseEventBuilder event) throws java.io.IOException {
      entered.countDown();
      try { if(!release.await(6,java.util.concurrent.TimeUnit.SECONDS))throw new java.io.IOException("test writer deadline"); }
      catch(InterruptedException e){Thread.currentThread().interrupt();throw new java.io.IOException(e);}
    }
    @Override public void onTimeout(Runnable callback) { timeoutCallback=callback; }
  }

  @Test void twoBlockedWritersDoNotStarveAnUnrelatedStream() throws Exception {
    var jobs=mock(JobService.class);
    when(jobs.get(anyString(),anyString())).thenReturn(Map.of("state","SUCCEEDED"));
    when(jobs.events(anyString(),anyString(),anyLong())).thenReturn(List.of(event(1)));
    var entered=new java.util.concurrent.CountDownLatch(2);var release=new java.util.concurrent.CountDownLatch(1);
    var count=new java.util.concurrent.atomic.AtomicInteger();
    var service=new JobEvents(jobs,new Support(new ObjectMapper())) {
      @Override org.springframework.web.servlet.mvc.method.annotation.SseEmitter createEmitter() {
        return count.incrementAndGet()<=2?new SlowEmitter(entered,release):super.createEmitter();
      }
    };
    try {
      service.open("o","slow1",0);service.open("o","slow2",0);
      assertTrue(entered.await(2,java.util.concurrent.TimeUnit.SECONDS));
      service.open("o","fast",0);
      verify(jobs,timeout(1500)).events("o","fast",0);
    }finally{release.countDown();service.close();}
  }

  @Test void timeoutKeepsAdmissionUntilBlockedWriterPhysicallyExits() throws Exception {
    var jobs=mock(JobService.class);
    when(jobs.get(anyString(),anyString())).thenReturn(Map.of("state","RUNNING"));
    when(jobs.events(eq("o"),eq("slow"),anyLong())).thenReturn(List.of(event(1)));
    when(jobs.events(eq("o"),startsWith("idle"),anyLong())).thenReturn(List.of());
    var entered=new java.util.concurrent.CountDownLatch(1);var release=new java.util.concurrent.CountDownLatch(1);
    var slow=new SlowEmitter(entered,release);var count=new java.util.concurrent.atomic.AtomicInteger();
    var service=new JobEvents(jobs,new Support(new ObjectMapper())) {
      @Override org.springframework.web.servlet.mvc.method.annotation.SseEmitter createEmitter() {return count.incrementAndGet()==1?slow:super.createEmitter();}
    };
    try {
      service.open("o","slow",0);assertTrue(entered.await(2,java.util.concurrent.TimeUnit.SECONDS));
      for(int i=0;i<47;i++)service.open("o","idle"+i,0);
      slow.timeoutCallback.run();
      assertThrows(org.springframework.web.server.ResponseStatusException.class,()->service.open("o","overflow",0));
      release.countDown();
      org.awaitility.Awaitility.await().atMost(java.time.Duration.ofSeconds(2)).untilAsserted(()->assertDoesNotThrow(()->service.open("o","replacement",0)));
    }finally{release.countDown();service.close();}
  }

  private Map<String,Object> event(long seq) {
    return Map.of("seq",seq,"kind","token","generation",1,"body","{\"text\":\"x\"}");
  }

  @Test void completedJobsDrainEveryPageBeforeClosing() {
    var jobs=mock(JobService.class);
    when(jobs.get("owner","job")).thenReturn(Map.of("state","SUCCEEDED"));
    when(jobs.events(eq("owner"),eq("job"),anyLong())).thenAnswer(call->{
      long after=call.getArgument(2);
      var rows=new ArrayList<Map<String,Object>>();
      for(long i=after+1;i<=Math.min(701,after+JobService.EVENT_PAGE_SIZE);i++)rows.add(event(i));
      return rows;
    });
    var service=new JobEvents(jobs,new Support(new ObjectMapper()));
    try {
      service.open("owner","job",0);
      verify(jobs,timeout(4000).atLeast(3)).events(eq("owner"),eq("job"),anyLong());
      var cursor=ArgumentCaptor.forClass(Long.class);
      verify(jobs,times(3)).events(eq("owner"),eq("job"),cursor.capture());
      assertEquals(List.of(0L,300L,600L),cursor.getAllValues());
    }finally{service.close();}
  }

  @Test void completionBetweenPageReadAndNextStateReadDoesNotDropFinalEvent() {
    var jobs=mock(JobService.class);var finished=new AtomicBoolean(false);
    when(jobs.get("owner","job")).thenAnswer(c->Map.of("state",finished.get()?"SUCCEEDED":"RUNNING"));
    when(jobs.events(eq("owner"),eq("job"),anyLong())).thenAnswer(call->{
      long after=call.getArgument(2);
      if(after==0){finished.set(true);return List.of(event(1));}
      if(after==1)return List.of(event(2));
      return List.of();
    });
    var service=new JobEvents(jobs,new Support(new ObjectMapper()));
    try {
      service.open("owner","job",0);
      verify(jobs,timeout(3000)).events("owner","job",1);
    }finally{service.close();}
  }
}
