package cn.hm.videoatlas;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ResponseStatusException;

@Component
public class Support {
  private final ObjectMapper mapper;

  public Support(ObjectMapper mapper) {
    this.mapper =
        mapper
            .copy()
            .enable(com.fasterxml.jackson.databind.SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS);
  }

  public static long now() {
    return System.currentTimeMillis();
  }

  public static String id() {
    return UUID.randomUUID().toString();
  }

  public String json(Object value) {
    try {
      return mapper.writeValueAsString(value);
    } catch (Exception e) {
      throw new IllegalArgumentException("Invalid JSON value", e);
    }
  }

  public Map<String, Object> object(String value) {
    try {
      return mapper.readValue(value, new TypeReference<>() {});
    } catch (Exception e) {
      throw new IllegalArgumentException("Invalid JSON object", e);
    }
  }

  public static String sha(String text) {
    return hexDigest(text.getBytes(StandardCharsets.UTF_8));
  }

  public static String hexDigest(byte[] bytes) {
    try {
      return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    } catch (Exception e) {
      throw new IllegalStateException(e);
    }
  }

  public static String text(String value, int limit) {
    if (value == null || value.isBlank() || value.strip().length() > limit) bad("输入为空或超过长度限制");
    return value.strip();
  }

  public static void bad(String message) {
    throw new ResponseStatusException(HttpStatus.BAD_REQUEST, message);
  }

  public static void conflict(String message) {
    throw new ResponseStatusException(HttpStatus.CONFLICT, message);
  }

  public static void missing() {
    throw new ResponseStatusException(HttpStatus.NOT_FOUND, "资源不存在");
  }

  public static long number(Map<String, Object> row, String name) {
    return ((Number) row.get(name)).longValue();
  }
}
