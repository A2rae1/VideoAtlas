package cn.hm.videoatlas;

import jakarta.annotation.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.*;
import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.common.message.Message;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

@Component
public class QueueBridge {
  private static final String TOPIC = "videoatlas_tasks_v1";
  private final JdbcTemplate db;
  private final JobService jobs;
  private final Support codec;
  private final TraceService traces;
  private final String mode, namesrv;
  private DefaultMQProducer producer;
  private DefaultMQPushConsumer consumer;

  public QueueBridge(
      JdbcTemplate db,
      JobService jobs,
      Support codec,
      TraceService traces,
      @Value("${atlas.queue}") String mode,
      @Value("${atlas.mq.namesrv}") String namesrv) {
    this.db = db;
    this.jobs = jobs;
    this.codec = codec;
    this.traces = traces;
    this.mode = mode;
    this.namesrv = namesrv;
  }

  @PostConstruct
  public void start() throws Exception {
    if (!mode.equals("rocketmq")) return;
    producer = new DefaultMQProducer("videoatlas_dispatch");
    producer.setNamesrvAddr(namesrv);
    producer.setRetryTimesWhenSendFailed(0);
    producer.start();
    consumer = new DefaultMQPushConsumer("videoatlas_readiness");
    consumer.setNamesrvAddr(namesrv);
    consumer.subscribe(TOPIC, "*");
    consumer.setConsumeThreadMin(1);
    consumer.setConsumeThreadMax(2);
    consumer.setMaxReconsumeTimes(5);
    consumer.registerMessageListener(
        (MessageListenerConcurrently)
            (messages, context) -> {
              try {
                for (var msg : messages) {
                  var payload = codec.object(new String(msg.getBody(), StandardCharsets.UTF_8));
                  try (var span = traces.start("mq.consume", (String) payload.get("traceparent"))) {
                    span.span().setAttribute("messaging.system", "rocketmq");
                    span.span().setAttribute("job.id", (String) payload.get("job"));
                    jobs.ready(
                        (String) payload.get("job"),
                        ((Number) payload.get("generation")).intValue());
                  }
                }
                return ConsumeConcurrentlyStatus.CONSUME_SUCCESS;
              } catch (Exception e) {
                return ConsumeConcurrentlyStatus.RECONSUME_LATER;
              }
            });
    consumer.start();
  }

  @Scheduled(fixedDelay = 1200)
  public void publish() {
    long now = Support.now();
    for (var row :
        db.queryForList(
            "SELECT * FROM dispatch_outbox WHERE state='PENDING' AND next_attempt<=? AND"
                + " lease_until<? ORDER BY next_attempt LIMIT 10",
            now,
            now)) {
      String id = (String) row.get("id");
      if (db.update(
              "UPDATE dispatch_outbox SET lease_until=? WHERE id=? AND state='PENDING' AND"
                  + " lease_until<?",
              now + 15000,
              id,
              now)
          != 1) continue;
      try {
        String job = (String) row.get("job_id");
        int generation = ((Number) row.get("generation")).intValue();
        var payload =
            codec.object(
                db.queryForObject("SELECT payload FROM work_job WHERE id=?", String.class, job));
        try (var span =
            traces.start(
                mode.equals("rocketmq") ? "mq.publish" : "queue.local.ready",
                (String) payload.get("traceparent"))) {
          span.span().setAttribute("job.id", job);
          span.span().setAttribute("messaging.system", mode);
          if (mode.equals("rocketmq")) {
            var msg =
                new Message(
                    TOPIC,
                    codec
                        .json(
                            Map.of(
                                "job",
                                job,
                                "generation",
                                generation,
                                "traceparent",
                                TraceService.parent()))
                        .getBytes(StandardCharsets.UTF_8));
            msg.setKeys(id);
            producer.send(msg);
          } else jobs.ready(job, generation);
        }
        db.update("UPDATE dispatch_outbox SET state='SENT',lease_until=0 WHERE id=?", id);
      } catch (Exception e) {
        db.update(
            "UPDATE dispatch_outbox SET attempts=attempts+1,next_attempt=?,lease_until=0 WHERE"
                + " id=?",
            now + 5000,
            id);
      }
    }
    // A published-but-lost notification is repaired from durable task state.
    db.update(
        "UPDATE dispatch_outbox SET state='PENDING',next_attempt=0,lease_until=0 WHERE state='SENT'"
            + " AND job_id IN (SELECT id FROM work_job WHERE state='QUEUED' AND updated<?)",
        now - 30000);
    db.update(
        "UPDATE work_job SET state='FAILED',error_code='RETRY_LIMIT',updated=? WHERE"
            + " state='RUNNING' AND lease_until<? AND attempts>=5",
        now,
        now);
  }

  @PreDestroy
  public void close() {
    if (consumer != null) consumer.shutdown();
    if (producer != null) producer.shutdown();
  }
}
