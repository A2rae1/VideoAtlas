package cn.hm.videoatlas;

import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class LibraryService {
  private final JdbcTemplate db;

  public LibraryService(JdbcTemplate db) {
    this.db = db;
  }

  public Map<String, Object> course(String owner, String id) {
    var rows = db.queryForList("SELECT * FROM course WHERE id=? AND owner_id=?", id, owner);
    if (rows.isEmpty()) Support.missing();
    return rows.get(0);
  }

  public Map<String, Object> asset(String owner, String id) {
    var rows = db.queryForList("SELECT * FROM asset WHERE id=? AND owner_id=?", id, owner);
    if (rows.isEmpty()) Support.missing();
    return rows.get(0);
  }

  public Map<String, Object> conversation(String owner, String id) {
    var rows = db.queryForList("SELECT * FROM conversation WHERE id=? AND owner_id=?", id, owner);
    if (rows.isEmpty()) Support.missing();
    return rows.get(0);
  }

  public List<Map<String, Object>> courses(String owner) {
    return db.queryForList("SELECT * FROM course WHERE owner_id=? ORDER BY created DESC", owner);
  }

  public Map<String, Object> createCourse(String owner, String title) {
    String id = Support.id();
    db.update(
        "INSERT INTO course VALUES(?,?,?,?)", id, owner, Support.text(title, 160), Support.now());
    return course(owner, id);
  }

  public List<Map<String, Object>> assets(String owner, String course) {
    course(owner, course);
    return db.queryForList(
        "SELECT * FROM asset WHERE course_id=? AND owner_id=? ORDER BY created", course, owner);
  }

  public List<Map<String, Object>> conversations(String owner, String course) {
    course(owner, course);
    return db.queryForList(
        "SELECT * FROM conversation WHERE course_id=? AND owner_id=? ORDER BY created DESC",
        course,
        owner);
  }

  public Map<String, Object> createConversation(
      String owner, String course, String title, String asset) {
    course(owner, course);
    if (asset != null && !asset.isBlank() && !course.equals(asset(owner, asset).get("course_id")))
      Support.bad("视频不属于当前课程");
    String id = Support.id();
    db.update(
        "INSERT INTO conversation VALUES(?,?,?,?,?,?)",
        id,
        course,
        owner,
        Support.text(title, 160),
        asset == null || asset.isBlank() ? null : asset,
        Support.now());
    return conversation(owner, id);
  }

  public List<Map<String, Object>> messages(String owner, String conversation) {
    conversation(owner, conversation);
    return db.queryForList(
        "SELECT * FROM message WHERE conversation_id=? ORDER BY created,id", conversation);
  }

  public List<Map<String, Object>> spans(String owner, String asset) {
    return spans(owner, asset, null);
  }

  public List<Map<String, Object>> spans(String owner, String asset, Integer revision) {
    var row = asset(owner, asset);
    int selected = revision == null ? ((Number) row.get("revision")).intValue() : revision;
    if (selected < 1 || selected > ((Number) row.get("revision")).intValue()) Support.missing();
    return db.queryForList(
        "SELECT * FROM evidence_span WHERE asset_id=? AND revision=? ORDER BY"
            + " start_ms,page_no,span_id",
        asset,
        selected);
  }

  // Called inside JobService's submission transaction, after the idempotency replay check.
  public void prepareIngest(String owner, String asset) {
    var row =
        db.queryForMap("SELECT * FROM asset WHERE id=? AND owner_id=? FOR UPDATE", asset, owner);
    if (row.get("object_key") == null || !Set.of("UPLOADED", "READY").contains(row.get("state")))
      Support.conflict("资料尚未上传完成");
    if (row.get("state").equals("READY")) {
      int prior = ((Number) row.get("revision")).intValue();
      db.update("UPDATE asset SET revision=revision+1,state='UPLOADED' WHERE id=?", asset);
      carryCorrections(asset, prior);
    }
  }

  private void carryCorrections(String asset, int prior) {
    db.update(
        "INSERT INTO correction(asset_id,revision,span_id,text_body,parser_fingerprint) SELECT"
            + " asset_id,?,span_id,text_body,parser_fingerprint FROM correction WHERE asset_id=?"
            + " AND revision=?",
        prior + 1,
        asset,
        prior);
  }

  @Transactional
  public Map<String, Object> correct(
      String owner, String asset, int expected, String span, String text) {
    var originals = db.queryForList("SELECT * FROM asset WHERE id=? AND owner_id=? FOR UPDATE",asset,owner);
    if(originals.isEmpty())Support.missing();
    var original=originals.get(0);
    String clean = Support.text(text, 3000);
    if (db.queryForObject(
            "SELECT COUNT(*) FROM evidence_span WHERE asset_id=? AND revision=? AND span_id=?",
            Integer.class,
            asset,
            expected,
            span)
        == 0) Support.missing();
    int changed =
        db.update(
            "UPDATE asset SET revision=revision+1,state='UPLOADED' WHERE id=? AND owner_id=? AND"
                + " revision=? AND state='READY'",
            asset,
            owner,
            expected);
    if (changed != 1) Support.conflict("资料已更新或正在处理，请刷新");
    carryCorrections(asset, expected);
    db.update(
        "DELETE FROM correction WHERE asset_id=? AND revision=? AND span_id=?",
        asset,
        expected + 1,
        span);
    db.update(
        "INSERT INTO correction VALUES(?,?,?,?,?)",
        asset,
        expected + 1,
        span,
        clean,
        original.get("parser_fingerprint"));
    return asset(owner, asset);
  }

  public List<Map<String, Object>> sourceManifest(
      String owner, String course, String asset, boolean readyOnly) {
    course(owner, course);
    String sql =
        "SELECT"
            + " id,name,kind,object_key,content_hash,byte_size,revision,state,index_key,parser_fingerprint,embedding_model"
            + " FROM asset WHERE owner_id=? AND course_id=?";
    var args = new ArrayList<Object>(List.of(owner, course));
    if (asset != null && !asset.isBlank()) {
      sql += " AND id=?";
      args.add(asset);
    }
    if (readyOnly) sql += " AND state='READY'";
    return db.queryForList(sql + " ORDER BY id", args.toArray());
  }
}
