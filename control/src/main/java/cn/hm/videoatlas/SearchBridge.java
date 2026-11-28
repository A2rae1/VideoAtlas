package cn.hm.videoatlas;

import java.net.http.HttpClient;
import java.time.Duration;
import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClient;
import org.springframework.web.server.ResponseStatusException;

/** User identity and current source scope are derived here, never from tool arguments. */
@Service
public class SearchBridge {
  private final LibraryService library;
  private final Admission admission;
  private final RestClient worker;

  public SearchBridge(
      LibraryService library,
      Admission admission,
      @Value("${atlas.worker:http://127.0.0.1:8097}") String url,
      @Value("${atlas.internal}") String token) {
    this.library = library;
    this.admission = admission;
    var factory =
        new JdkClientHttpRequestFactory(
            HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build());
    factory.setReadTimeout(Duration.ofSeconds(30));
    worker =
        RestClient.builder()
            .baseUrl(url)
            .requestFactory(factory)
            .defaultHeader("X-Atlas-Internal", token)
            .build();
  }

  public Object search(String owner, String course, String query) {
    String text = Support.text(query, 1000);
    var sources = library.sourceManifest(owner, course, null, true);
    if (sources.isEmpty()) return List.of();
    if (sources.size() > 100) Support.bad("单次检索最多100份资料");
    admission.check(owner);
    try {
      return worker
          .post()
          .uri("/internal/search")
          .body(Map.of("owner", owner, "course", course, "sources", sources, "query", text))
          .retrieve()
          .body(List.class);
    } catch (Exception e) {
      throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "检索暂时不可用，请稍后重试");
    }
  }
}
