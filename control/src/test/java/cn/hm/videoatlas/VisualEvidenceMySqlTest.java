package cn.hm.videoatlas;

import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

/** Same boundary tests on a named disposable schema, never the application database. */
@EnabledIfEnvironmentVariable(named="VISUAL_AUDIT_REAL",matches="true")
class VisualEvidenceMySqlTest extends VisualEvidenceTest {
  @DynamicPropertySource static void database(DynamicPropertyRegistry p) {
    p.add("spring.datasource.url",()->"jdbc:mysql://127.0.0.1:13408/visual_r9_audit?connectionTimeZone=UTC&forceConnectionTimeZoneToSession=true");
    p.add("spring.datasource.driver-class-name",()->"com.mysql.cj.jdbc.Driver");
    p.add("spring.datasource.username",()->"visual_r9_auditor");
    p.add("spring.datasource.password",()->"disposable-visual-r9-only");
  }
}
