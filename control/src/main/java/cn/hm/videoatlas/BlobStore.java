package cn.hm.videoatlas;

import io.minio.*;
import java.io.*;
import java.nio.file.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class BlobStore {
  private final Path root;
  private final MinioClient s3;
  private final String bucket;

  public BlobStore(
      @Value("${atlas.data}") String data,
      @Value("${atlas.storage}") String mode,
      @Value("${atlas.s3.endpoint}") String endpoint,
      @Value("${atlas.s3.access}") String access,
      @Value("${atlas.s3.secret}") String secret,
      @Value("${atlas.s3.bucket}") String bucket)
      throws IOException {
    this.root = Path.of(data, "objects").toAbsolutePath().normalize();
    Files.createDirectories(root);
    this.bucket = bucket;
    this.s3 =
        mode.equals("s3")
            ? MinioClient.builder().endpoint(endpoint).credentials(access, secret).build()
            : null;
  }

  private Path local(String key) {
    if (!key.matches("[a-zA-Z0-9/_\\-.]+") || key.contains("..") || key.startsWith("/"))
      throw new IllegalArgumentException("Invalid object key");
    Path path = root.resolve(key).normalize();
    if (!path.startsWith(root)) throw new IllegalArgumentException("Invalid object path");
    return path;
  }

  public void put(String key, InputStream content, long size) {
    local(key);
    try {
      if (s3 != null) {
        if (!s3.bucketExists(BucketExistsArgs.builder().bucket(bucket).build())) {
          try {
            s3.makeBucket(MakeBucketArgs.builder().bucket(bucket).build());
          } catch (Exception race) {
            if (!s3.bucketExists(BucketExistsArgs.builder().bucket(bucket).build())) throw race;
          }
        }
        s3.putObject(
            PutObjectArgs.builder().bucket(bucket).object(key).stream(
                    content, size, 5 * 1024 * 1024)
                .build());
      } else {
        Path path = local(key);
        Files.createDirectories(path.getParent());
        Path temp = Files.createTempFile(path.getParent(), "object-", ".part");
        try {
          Files.copy(content, temp, StandardCopyOption.REPLACE_EXISTING);
          Files.move(temp, path, StandardCopyOption.REPLACE_EXISTING);
        } finally {
          Files.deleteIfExists(temp);
        }
      }
    } catch (Exception e) {
      throw new IllegalStateException("Object storage write failed", e);
    }
  }

  public long size(String key) {
    try {
      return s3 == null
          ? Files.size(local(key))
          : s3.statObject(StatObjectArgs.builder().bucket(bucket).object(key).build()).size();
    } catch (Exception e) {
      throw new IllegalStateException("Object storage read failed", e);
    }
  }

  public InputStream open(String key, long offset, long length) {
    local(key);
    try {
      if (s3 != null)
        return s3.getObject(
            GetObjectArgs.builder()
                .bucket(bucket)
                .object(key)
                .offset(offset)
                .length(length)
                .build());
      InputStream stream = Files.newInputStream(local(key));
      stream.skipNBytes(offset);
      return new FilterInputStream(stream) {
        long remaining = length;

        @Override
        public int read() throws IOException {
          if (remaining <= 0) return -1;
          int n = super.read();
          if (n >= 0) remaining--;
          return n;
        }

        @Override
        public int read(byte[] b, int o, int l) throws IOException {
          if (remaining <= 0) return -1;
          int n = super.read(b, o, (int) Math.min(l, remaining));
          if (n > 0) remaining -= n;
          return n;
        }
      };
    } catch (Exception e) {
      throw new IllegalStateException("Object storage read failed", e);
    }
  }
}
