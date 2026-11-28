package cn.hm.videoatlas;

import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

/** Same transaction/concurrency contract, executed against an isolated MySQL schema. */
@EnabledIfEnvironmentVariable(named = "ATLAS_MYSQL_TEST", matches = "true")
class MySqlWorkflowTest extends WorkflowTest {
  @DynamicPropertySource
  static void mysql(DynamicPropertyRegistry properties) {
    if("true".equals(System.getenv("OPTIMIZATION_AUDIT_REAL"))) {
      properties.add("spring.datasource.url",()->"jdbc:mysql://127.0.0.1:13416/video_audit?connectionTimeZone=UTC&forceConnectionTimeZoneToSession=true");
      properties.add("spring.datasource.username",()->"audit");
      properties.add("spring.datasource.password",()->"audit-disposable-only");
      return;
    }
    String url = System.getenv("ATLAS_DB_URL");
    if (url == null || !url.startsWith("jdbc:mysql://127.0.0.1:13408/videoatlas?"))
      throw new IllegalStateException("Expected the VideoAtlas local database");
    properties.add("spring.datasource.url", () -> url.replace("/videoatlas?", "/videoatlas_test?"));
    properties.add("spring.datasource.username", () -> System.getenv("ATLAS_DB_USER"));
    properties.add("spring.datasource.password", () -> System.getenv("ATLAS_DB_PASSWORD"));
  }
}
