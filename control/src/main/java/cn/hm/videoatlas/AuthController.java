package cn.hm.videoatlas;

import java.time.Instant;
import java.util.*;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.http.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.*;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/api/auth")
public class AuthController {
  public record Credentials(String email, String password) {}

  private final JdbcTemplate db;
  private final BCryptPasswordEncoder passwords;
  private final JwtEncoder tokens;

  public AuthController(JdbcTemplate db, BCryptPasswordEncoder passwords, JwtEncoder tokens) {
    this.db = db;
    this.passwords = passwords;
    this.tokens = tokens;
  }

  @PostMapping("/register")
  public Map<String, Object> register(@RequestBody Credentials input) {
    String email = email(input.email());
    if (input.password() == null
        || input.password().length() < 8
        || input.password().getBytes(java.nio.charset.StandardCharsets.UTF_8).length > 72)
      Support.bad("密码至少8个字符，且UTF-8编码不超过72字节");
    String id = Support.id();
    try {
      db.update(
          "INSERT INTO atlas_user VALUES(?,?,?,?)",
          id,
          email,
          passwords.encode(input.password()),
          Support.now());
    } catch (DuplicateKeyException e) {
      Support.conflict("该邮箱已注册");
    }
    return token(id, email);
  }

  @PostMapping("/login")
  public Map<String, Object> login(@RequestBody Credentials input) {
    var rows =
        db.queryForList(
            "SELECT id,email,password_hash FROM atlas_user WHERE email=?", email(input.email()));
    if (rows.isEmpty()
        || input.password() == null
        || input.password().getBytes(java.nio.charset.StandardCharsets.UTF_8).length > 72
        || !passwords.matches(input.password(), (String) rows.get(0).get("password_hash")))
      throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "邮箱或密码不正确");
    return token((String) rows.get(0).get("id"), (String) rows.get(0).get("email"));
  }

  private String email(String value) {
    String email = Support.text(value, 160).toLowerCase(Locale.ROOT);
    if (!email.matches("[^\\s@]+@[^\\s@]+\\.[^\\s@]+")) Support.bad("邮箱格式不正确");
    return email;
  }

  private Map<String, Object> token(String id, String email) {
    var claims =
        JwtClaimsSet.builder()
            .issuer("video-atlas")
            .subject(id)
            .issuedAt(Instant.now())
            .expiresAt(Instant.now().plusSeconds(43200))
            .claim("email", email)
            .build();
    return Map.of(
        "token",
        tokens
            .encode(JwtEncoderParameters.from(JwsHeader.with(MacAlgorithm.HS256).build(), claims))
            .getTokenValue(),
        "user",
        Map.of("id", id, "email", email));
  }
}
