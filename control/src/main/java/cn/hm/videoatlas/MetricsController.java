package cn.hm.videoatlas;

import io.micrometer.prometheusmetrics.PrometheusMeterRegistry;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
public class MetricsController {
  private final PrometheusMeterRegistry registry;
  private final JdbcTemplate db;
  private final String secret;

  public MetricsController(
      PrometheusMeterRegistry registry, JdbcTemplate db, @Value("${atlas.metrics}") String secret) {
    this.registry = registry;
    this.db = db;
    this.secret = secret;
  }

  @GetMapping(value = "/internal/metrics", produces = "text/plain;version=0.0.4;charset=utf-8")
  public String metrics(
      @RequestHeader(value = "Authorization", defaultValue = "") String token,
      @RequestHeader(value = "X-Atlas-Internal", defaultValue = "") String internal) {
    if (secret.length() < 32 || (!equal(secret, internal) && !equal("Bearer " + secret, token)))
      throw new ResponseStatusException(HttpStatus.UNAUTHORIZED);
    var text = new StringBuilder(registry.scrape());
    text.append("\n# TYPE videoatlas_jobs gauge\n");
    for (var row : db.queryForList("SELECT state,COUNT(*) total FROM work_job GROUP BY state"))
      text.append("videoatlas_jobs{state=\"")
          .append(row.get("state"))
          .append("\"} ")
          .append(row.get("total"))
          .append('\n');
    text.append("# TYPE videoatlas_model_upper_cny gauge\nvideoatlas_model_upper_cny ")
        .append(
            db.queryForObject(
                "SELECT upper_cny FROM budget_account WHERE id=1", java.math.BigDecimal.class))
        .append('\n');
    return text.toString();
  }

  private boolean equal(String a, String b) {
    return MessageDigest.isEqual(
        a.getBytes(StandardCharsets.UTF_8), b.getBytes(StandardCharsets.UTF_8));
  }
}
