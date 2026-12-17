package cn.hm.videoatlas;

import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

@EnabledIfEnvironmentVariable(named="OPTIMIZATION_AUDIT_REAL",matches="true")
class JobFencingMySqlTest extends JobFencingTest {
  @DynamicPropertySource static void mysql(DynamicPropertyRegistry p) {
    p.add("spring.datasource.url",()->"jdbc:mysql://127.0.0.1:13416/video_audit?connectionTimeZone=UTC&forceConnectionTimeZoneToSession=true");
    p.add("spring.datasource.driver-class-name",()->"com.mysql.cj.jdbc.Driver");
    p.add("spring.datasource.username",()->"audit");
    p.add("spring.datasource.password",()->"audit-disposable-only");
  }
}
