package cn.hm.videoatlas;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.springframework.http.*;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.servlet.mvc.method.annotation.StreamingResponseBody;

@RestController
public class MediaController {
  private final LibraryService library;
  private final BlobStore blobs;
  private final byte[] key;
  private final VisualEvidenceService visuals;

  public MediaController(LibraryService library, BlobStore blobs, byte[] signingKey, VisualEvidenceService visuals) {
    this.library = library;
    this.blobs = blobs;
    key = signingKey;
    this.visuals = visuals;
  }

  @GetMapping("/api/frames/{id}")
  public ResponseEntity<StreamingResponseBody> frame(@AuthenticationPrincipal Jwt jwt,@PathVariable String id) {
    var receipt=visuals.owned(jwt.getSubject(),id);
    long size=Support.number(receipt,"byte_size");
    return ResponseEntity.ok().contentType(MediaType.IMAGE_JPEG).contentLength(size)
        .header("Cache-Control","private, no-store").header("X-Content-Type-Options","nosniff")
        .body(out->{try(var in=blobs.open((String)receipt.get("object_key"),0,size)){in.transferTo(out);}});
  }

  private String signature(String asset, String owner, long expires) {
    try {
      var mac = Mac.getInstance("HmacSHA256");
      mac.init(new SecretKeySpec(key, "HmacSHA256"));
      return HexFormat.of()
          .formatHex(
              mac.doFinal((asset + "|" + owner + "|" + expires).getBytes(StandardCharsets.UTF_8)));
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }

  @PostMapping("/api/assets/{id}/playback")
  public Map<String, Object> playback(@AuthenticationPrincipal Jwt jwt, @PathVariable String id) {
    var asset = library.asset(jwt.getSubject(), id);
    if (asset.get("object_key") == null) Support.conflict("文件尚未上传完成");
    long expiry = Support.now() + 900000;
    return Map.of(
        "url",
        "/media/"
            + id
            + "?owner="
            + jwt.getSubject()
            + "&expires="
            + expiry
            + "&signature="
            + signature(id, jwt.getSubject(), expiry),
        "expires",
        expiry);
  }

  @GetMapping("/media/{id}")
  public ResponseEntity<StreamingResponseBody> content(
      @PathVariable String id,
      @RequestParam String owner,
      @RequestParam long expires,
      @RequestParam String signature,
      @RequestHeader(value = "Range", required = false) String range) {
    if (expires < Support.now()
        || expires > Support.now() + 900000
        || !MessageDigest.isEqual(
            signature(id, owner, expires).getBytes(StandardCharsets.US_ASCII),
            signature.getBytes(StandardCharsets.US_ASCII)))
      throw new ResponseStatusException(HttpStatus.UNAUTHORIZED);
    var asset = library.asset(owner, id);
    String object = (String) asset.get("object_key");
    if (object == null) Support.missing();
    long size = blobs.size(object), start = 0, end = size - 1;
    boolean partial = range != null;
    if (range != null) {
      try {
        if (!range.matches("bytes=\\d*-\\d*")) throw new IllegalArgumentException();
        String[] parts = range.substring(6).split("-", -1);
        if (parts[0].isEmpty()) {
          long suffix = Long.parseLong(parts[1]);
          if (suffix < 1) throw new IllegalArgumentException();
          start = Math.max(0, size - suffix);
        } else {
          start = Long.parseLong(parts[0]);
          if (!parts[1].isEmpty()) end = Math.min(end, Long.parseLong(parts[1]));
        }
        if (start < 0 || start >= size || end < start) throw new IllegalArgumentException();
      } catch (Exception e) {
        return ResponseEntity.status(416).header("Content-Range", "bytes */" + size).build();
      }
    }
    long offset = start, length = end - start + 1;
    StreamingResponseBody body =
        out -> {
          try (var input = blobs.open(object, offset, length)) {
            input.transferTo(out);
          }
        };
    String name = ((String) asset.get("name")).toLowerCase(Locale.ROOT);
    String mime =
        asset.get("kind").equals("PDF")
            ? "application/pdf"
            : name.endsWith("webm")
                ? "video/webm"
                : asset.get("kind").equals("VIDEO") ? "video/mp4" : "text/plain;charset=UTF-8";
    var response =
        ResponseEntity.status(partial ? 206 : 200)
            .header("Accept-Ranges", "bytes")
            .header("Cache-Control", "private, max-age=0")
            .header("X-Content-Type-Options", "nosniff")
            .contentType(MediaType.parseMediaType(mime))
            .contentLength(length);
    if (partial) response.header("Content-Range", "bytes " + start + "-" + end + "/" + size);
    return response.body(body);
  }
}
