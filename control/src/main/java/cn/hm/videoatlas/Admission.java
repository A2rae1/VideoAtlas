package cn.hm.videoatlas;

import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ResponseStatusException;

@Component
public class Admission {
  private final StringRedisTemplate redis;
  private final boolean enabled;

  private record Window(long slot, int count) {}

  private final Map<String, Window> windows = new ConcurrentHashMap<>();
  private final DefaultRedisScript<Long> script =
      new DefaultRedisScript<>(
          "local n=redis.call('INCR',KEYS[1]);if n==1 then redis.call('EXPIRE',KEYS[1],61)"
              + " end;return n",
          Long.class);

  public Admission(StringRedisTemplate redis, @Value("${atlas.redis.enabled}") boolean enabled) {
    this.redis = redis;
    this.enabled = enabled;
  }

  public void check(String owner) {
    long slot = Support.now() / 60000, count;
    if (enabled) {
      try {
        Long n = redis.execute(script, List.of("videoatlas:admit:" + owner + ":" + slot));
        count = n == null ? Long.MAX_VALUE : n;
      } catch (Exception e) {
        throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "请求保护服务暂不可用，请稍后重试");
      }
    } else {
      count =
          windows
              .compute(
                  owner,
                  (k, v) ->
                      v == null || v.slot() != slot
                          ? new Window(slot, 1)
                          : new Window(slot, v.count() + 1))
              .count();
      if (windows.size() > 5000) windows.entrySet().removeIf(e -> e.getValue().slot() < slot);
    }
    if (count > 30) throw new ResponseStatusException(HttpStatus.TOO_MANY_REQUESTS, "请求过于频繁，请稍后再试");
  }
}
