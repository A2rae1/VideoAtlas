package cn.hm.videoatlas;

import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/** A corrected source version and its durable reindex request commit together. */
@Service
public class MaterialRevisionService {
  private final JdbcTemplate db;
  private final LibraryService library;
  private final JobService jobs;

  public MaterialRevisionService(JdbcTemplate db,LibraryService library,JobService jobs) {
    this.db=db;this.library=library;this.jobs=jobs;
  }

  @Transactional
  public Map<String,Object> correct(String owner,String id,int revision,String span,String text) {
    // Same owner -> job/asset ordering as task submission, before any source version mutation.
    db.queryForMap("SELECT id FROM atlas_user WHERE id=? FOR UPDATE",owner);
    var asset=library.correct(owner,id,revision,span,text);
    return jobs.submit(owner,(String)asset.get("course_id"),id,null,"INGEST",Map.of(),
        "correction:"+id+":"+asset.get("revision"));
  }
}
