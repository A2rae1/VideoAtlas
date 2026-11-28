package cn.hm.videoatlas;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class BudgetService {
  private final JdbcTemplate db;
  private final JobService jobs;

  public BudgetService(JdbcTemplate db, JobService jobs) {
    this.db = db;
    this.jobs = jobs;
  }

  public List<Map<String, Object>> usage(String owner, String job, JobService jobs) {
    jobs.get(owner, job);
    return db.queryForList(
        "SELECT id,model,call_profile,state,upper_cny,prompt_tokens,completion_tokens,reasoning_tokens,latency_ms,created FROM"
            + " model_call WHERE job_id=? ORDER BY created",
        job);
  }

  public Map<String, Object> summary() {
    var row =
        new LinkedHashMap<>(
            db.queryForMap("SELECT upper_cny,cap_cny FROM budget_account WHERE id=1"));
    row.put("historic_calls", 1128);
    row.put("new_calls", db.queryForObject("SELECT COUNT(*) FROM model_call", Integer.class));
    return row;
  }

  @Transactional
  public String reserve(String job, String worker, int generation, String model) {
    return reserve(job,worker,generation,model,"standard");
  }

  @Transactional
  public String reserve(String job, String worker, int generation, String model, String profile) {
    if (!Set.of("deepseek-flash", "deepseek-v4-pro").contains(model)) Support.bad("模型未纳入费用上界配置");
    if (profile == null || !Set.of("standard","thinking-low-8k","thinking-high-8k").contains(profile))
      Support.bad("模型调用配置未纳入费用上界");
    int reserved=profile.equals("standard")?1:2;
    // Serialize cancellation/takeover with reservation before touching the shared account.
    db.queryForList("SELECT id FROM work_job WHERE id=? FOR UPDATE", job);
    jobs.requireLease(job, worker, generation);
    if (db.update(
            "UPDATE budget_account SET upper_cny=upper_cny+? WHERE id=1 AND upper_cny+?<=cap_cny",reserved,reserved)
        != 1) Support.conflict("累计模型预算不足");
    String id = Support.id();
    db.update(
        "INSERT INTO model_call(id,job_id,model,call_profile,state,upper_cny,created)"
            + " VALUES(?,?,?,?,'RESERVED',?,?)",
        id,
        job,
        model,
        profile,
        reserved,
        Support.now());
    return id;
  }

  @Transactional
  public void settle(String call, long input, long output, long latency, boolean notSent) {
    settle(call,input,output,latency,notSent,0);
  }

  @Transactional
  public void settle(String call, long input, long output, long latency, boolean notSent, long reasoning) {
    var rows = db.queryForList("SELECT * FROM model_call WHERE id=? FOR UPDATE", call);
    if (rows.isEmpty()) Support.missing();
    var row = rows.get(0);
    if (!row.get("state").equals("RESERVED")) return;
    if (input < 0 || output < 0 || latency < 0 || reasoning < 0 || reasoning > output
        || (notSent && (input != 0 || output != 0))) Support.bad("费用回报不合法");
    BigDecimal reserved=(BigDecimal)row.get("upper_cny");
    // Deliberately higher than the documented 2026-11-08 peak rates (9 / 27 CNY per M).
    BigDecimal upper =
        notSent
            ? BigDecimal.ZERO
            : BigDecimal.valueOf(input)
                .multiply(new BigDecimal("0.000030"))
                .add(BigDecimal.valueOf(output).multiply(new BigDecimal("0.000120")))
                .setScale(6, RoundingMode.UP);
    if (upper.compareTo(reserved) > 0) Support.conflict("用量超过预留上界，保留全部预留");
    db.update("UPDATE budget_account SET upper_cny=upper_cny-?+? WHERE id=1", reserved,upper);
    db.update(
        "UPDATE model_call SET state=?,upper_cny=?,prompt_tokens=?,completion_tokens=?,latency_ms=?,reasoning_tokens=?"
            + " WHERE id=?",
        notSent ? "NOT_SENT" : "SETTLED",
        upper,
        input,
        output,
        latency,
        reasoning,
        call);
  }
}
