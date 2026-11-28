package cn.hm.videoatlas;

import java.io.*;
import java.nio.file.*;
import java.security.MessageDigest;
import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

@Service
public class UploadService {
  public static final int PART_SIZE = 5 * 1024 * 1024;

  public record Request(
      String courseId, String name, String kind, long size, int parts, String sha256) {}

  private final JdbcTemplate db;
  private final LibraryService library;
  private final BlobStore blobs;
  private final TransactionTemplate tx;
  private final Path root;

  public UploadService(
      JdbcTemplate db,
      LibraryService library,
      BlobStore blobs,
      TransactionTemplate tx,
      @Value("${atlas.data}") String data)
      throws IOException {
    this.db = db;
    this.library = library;
    this.blobs = blobs;
    this.tx = tx;
    root = Path.of(data, "uploads").toAbsolutePath().normalize();
    Files.createDirectories(root);
  }

  public Map<String, Object> create(String owner, Request r) {
    library.course(owner, r.courseId());
    if (r.size() < 1
        || r.size() > 2L * 1024 * 1024 * 1024
        || r.parts() != (r.size() + PART_SIZE - 1) / PART_SIZE) Support.bad("文件大小或分片数不合法");
    if (r.sha256() == null || !r.sha256().matches("[0-9a-f]{64}")) Support.bad("需要完整文件SHA256");
    if (!Set.of("VIDEO", "PDF", "SUBTITLE").contains(r.kind())) Support.bad("不支持的资料类型");
    return tx.execute(
        status -> {
          String asset = Support.id(), upload = Support.id();
          db.update(
              "INSERT INTO"
                  + " asset(id,course_id,owner_id,name,kind,content_hash,byte_size,state,created)"
                  + " VALUES(?,?,?,?,?,?,?,'UPLOADING',?)",
              asset,
              r.courseId(),
              owner,
              Support.text(r.name(), 240),
              r.kind(),
              r.sha256(),
              r.size(),
              Support.now());
          db.update(
              "INSERT INTO"
                  + " upload_session(id,asset_id,owner_id,total_size,total_parts,content_hash,state,created)"
                  + " VALUES(?,?,?,?,?,?,'OPEN',?)",
              upload,
              asset,
              owner,
              r.size(),
              r.parts(),
              r.sha256(),
              Support.now());
          return Map.of("id", upload, "assetId", asset, "partSize", PART_SIZE);
        });
  }

  public Map<String, Object> session(String owner, String id) {
    var rows = db.queryForList("SELECT * FROM upload_session WHERE id=? AND owner_id=?", id, owner);
    if (rows.isEmpty()) Support.missing();
    return rows.get(0);
  }

  public Map<String, Object> status(String owner, String id) {
    var row = session(owner, id);
    return Map.of(
        "session",
        row,
        "parts",
        db.queryForList(
            "SELECT part_no,digest,byte_size FROM upload_part WHERE upload_id=? ORDER BY part_no",
            id));
  }

  public void part(
      String owner, String upload, int index, String digest, InputStream input, long size)
      throws IOException {
    var session = session(owner, upload);
    int total = ((Number) session.get("total_parts")).intValue();
    long expected =
        index == total - 1
            ? Support.number(session, "total_size") - (long) index * PART_SIZE
            : PART_SIZE;
    if (index < 0
        || index >= total
        || size != expected
        || digest == null
        || !digest.matches("[0-9a-f]{64}")) Support.bad("分片大小或校验值不合法");
    Path folder = root.resolve(upload);
    Files.createDirectories(folder);
    Path temp = Files.createTempFile(folder, "upload-", ".part");
    try {
      var hash = digest();
      long count = 0;
      try (var output = Files.newOutputStream(temp)) {
        byte[] buffer = new byte[65536];
        int n;
        while ((n = input.read(buffer)) != -1) {
          count += n;
          if (count > expected) Support.bad("分片超过限制");
          hash.update(buffer, 0, n);
          output.write(buffer, 0, n);
        }
      }
      if (count != expected || !HexFormat.of().formatHex(hash.digest()).equals(digest))
        Support.bad("分片校验失败");
      tx.executeWithoutResult(
          state -> {
            var locked =
                db.queryForMap("SELECT * FROM upload_session WHERE id=? FOR UPDATE", upload);
            if (!locked.get("state").equals("OPEN")) Support.conflict("上传会话已结束");
            var prior =
                db.queryForList(
                    "SELECT digest FROM upload_part WHERE upload_id=? AND part_no=?",
                    upload,
                    index);
            if (!prior.isEmpty()) {
              if (!prior.get(0).get("digest").equals(digest)) Support.conflict("重复分片内容不同");
              return;
            }
            try {
              Files.move(temp, folder.resolve(index + ".bin"), StandardCopyOption.REPLACE_EXISTING);
            } catch (IOException e) {
              throw new UncheckedIOException(e);
            }
            db.update("INSERT INTO upload_part VALUES(?,?,?,?)", upload, index, digest, size);
          });
    } finally {
      Files.deleteIfExists(temp);
    }
  }

  public Map<String, Object> complete(String owner, String upload) {
    session(owner, upload);
    String token = Support.id();
    var row =
        tx.execute(
            status -> {
              var locked =
                  db.queryForMap(
                      "SELECT * FROM upload_session WHERE id=? AND owner_id=? FOR UPDATE",
                      upload,
                      owner);
              if (locked.get("state").equals("COMPLETE")) return locked;
              if (locked.get("state").equals("MERGING")
                  && Support.number(locked, "merge_until") > Support.now())
                Support.conflict("文件正在校验合并，请查询上传状态");
              int count =
                  db.queryForObject(
                      "SELECT COUNT(*) FROM upload_part WHERE upload_id=?", Integer.class, upload);
              if (count != ((Number) locked.get("total_parts")).intValue())
                Support.conflict("还有分片没有上传");
              db.update(
                  "UPDATE upload_session SET state='MERGING',merge_token=?,merge_until=? WHERE"
                      + " id=?",
                  token,
                  Support.now() + 600000,
                  upload);
              return locked;
            });
    String asset = (String) row.get("asset_id");
    if (row.get("state").equals("COMPLETE")) return library.asset(owner, asset);
    Path merged = root.resolve(upload).resolve(token + ".assembled");
    int count = ((Number) row.get("total_parts")).intValue();
    try {
      var hash = digest();
      try (var output = Files.newOutputStream(merged)) {
        for (int i = 0; i < count; i++)
          try (var input = Files.newInputStream(root.resolve(upload).resolve(i + ".bin"))) {
            byte[] buffer = new byte[65536];
            int n;
            while ((n = input.read(buffer)) != -1) {
              hash.update(buffer, 0, n);
              output.write(buffer, 0, n);
            }
          }
      }
      if (Files.size(merged) != Support.number(row, "total_size")
          || !HexFormat.of().formatHex(hash.digest()).equals(row.get("content_hash")))
        Support.conflict("完整文件校验失败");
      String key = owner + "/" + asset + "/source";
      try (var input = Files.newInputStream(merged)) {
        blobs.put(key, input, Files.size(merged));
      }
      tx.executeWithoutResult(
          status -> {
            if (db.update(
                    "UPDATE upload_session SET state='COMPLETE',merge_until=0 WHERE id=? AND"
                        + " merge_token=? AND state='MERGING'",
                    upload,
                    token)
                != 1) Support.conflict("上传合并租约已变化，请刷新");
            db.update("UPDATE asset SET object_key=?,state='UPLOADED' WHERE id=?", key, asset);
          });
      for (int i = 0; i < count; i++)
        try {
          Files.deleteIfExists(root.resolve(upload).resolve(i + ".bin"));
        } catch (IOException ignored) {
        }
      return library.asset(owner, asset);
    } catch (Exception e) {
      db.update(
          "UPDATE upload_session SET state='OPEN',merge_until=0 WHERE id=? AND merge_token=? AND"
              + " state='MERGING'",
          upload,
          token);
      if (e instanceof RuntimeException runtime) throw runtime;
      throw new IllegalStateException("File assembly failed", e);
    } finally {
      try {
        Files.deleteIfExists(merged);
      } catch (IOException ignored) {
      }
    }
  }

  private MessageDigest digest() {
    try {
      return MessageDigest.getInstance("SHA-256");
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }
}
