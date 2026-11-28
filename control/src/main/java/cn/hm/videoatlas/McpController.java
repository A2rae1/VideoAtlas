package cn.hm.videoatlas;

import java.util.*;
import org.springframework.http.*;
import org.springframework.security.core.annotation.AuthenticationPrincipal;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

/** Stateless, read-only Streamable HTTP endpoint; MCP protocol 2025-06-18. */
@RestController
@RequestMapping("/api/mcp")
public class McpController {
  private static final String VERSION = "2025-06-18";
  private final LibraryService library;
  private final ArtifactService artifacts;
  private final SearchBridge search;
  private final Support codec;

  public McpController(
      LibraryService library, ArtifactService artifacts, SearchBridge search, Support codec) {
    this.library = library;
    this.artifacts = artifacts;
    this.search = search;
    this.codec = codec;
  }

  private void origin(String origin) {
    if (origin != null
        && !Set.of("http://127.0.0.1:8096", "http://localhost:8096").contains(origin))
      throw new ResponseStatusException(HttpStatus.FORBIDDEN, "来源不受信任");
  }

  @GetMapping
  public ResponseEntity<?> get(@RequestHeader(value = "Origin", required = false) String origin) {
    origin(origin);
    return ResponseEntity.status(405).header("Allow", "POST").build();
  }

  @PostMapping
  public ResponseEntity<?> post(
      @AuthenticationPrincipal Jwt jwt,
      @RequestBody Map<String, Object> request,
      @RequestHeader(value = "Origin", required = false) String origin,
      @RequestHeader(value = "MCP-Protocol-Version", required = false) String version) {
    origin(origin);
    Object id = request.get("id");
    String method = request.get("method") instanceof String s ? s : "";
    if (!"2.0".equals(request.get("jsonrpc")) || method.isBlank())
      return error(id, -32600, "Invalid request");
    if (!request.containsKey("id")) {
      if (method.equals("notifications/initialized") || method.equals("notifications/cancelled"))
        return ResponseEntity.accepted().build();
      return ResponseEntity.badRequest().build();
    }
    if (!(id instanceof String || id instanceof Number))
      return error(null, -32600, "Invalid request id");
    if (!method.equals("initialize") && !VERSION.equals(version))
      return ResponseEntity.badRequest()
          .body(Map.of("error", "MCP-Protocol-Version must be " + VERSION));
    try {
      var params = cast(request.getOrDefault("params", Map.of()));
      Object result;
      switch (method) {
        case "initialize" ->
            result =
                Map.of(
                    "protocolVersion",
                    VERSION,
                    "capabilities",
                    Map.of("tools", Map.of("listChanged", false)),
                    "serverInfo",
                    Map.of("name", "videoatlas", "version", "0.1.0"),
                    "instructions",
                    "Read the authenticated user's course evidence and learning materials; tools"
                        + " never run models or modify data.");
        case "ping" -> result = Map.of();
        case "tools/list" ->
            result =
                Map.of(
                    "tools",
                    List.of(
                        tool("list_courses", "列出当前用户的课程资料库", Map.of(), List.of()),
                        tool(
                            "search_course",
                            "检索当前用户课程的最新视频/课件证据",
                            Map.of("courseId", string(), "query", string()),
                            List.of("courseId", "query")),
                        tool(
                            "read_transcript",
                            "读取当前用户资料的最新时序文字",
                            Map.of("assetId", string()),
                            List.of("assetId")),
                        tool(
                            "read_learning_material",
                            "读取已保存的学习资料",
                            Map.of("artifactId", string()),
                            List.of("artifactId"))));
        case "tools/call" -> result = invoke(jwt.getSubject(), params);
        default -> {
          return error(id, -32601, "Method not found");
        }
      }
      return ResponseEntity.ok(Map.of("jsonrpc", "2.0", "id", id, "result", result));
    } catch (IllegalArgumentException | ClassCastException e) {
      return error(id, -32602, "Invalid params");
    }
  }

  private Object invoke(String owner, Map<String, Object> params) {
    String name = (String) params.get("name");
    var args = cast(params.getOrDefault("arguments", Map.of()));
    Object value;
    try {
      switch (name == null ? "" : name) {
        case "list_courses" -> {
          keys(args, Set.of());
          value = library.courses(owner);
        }
        case "search_course" -> {
          keys(args, Set.of("courseId", "query"));
          value = search.search(owner, (String) args.get("courseId"), (String) args.get("query"));
        }
        case "read_transcript" -> {
          keys(args, Set.of("assetId"));
          var spans = library.spans(owner, (String) args.get("assetId"));
          value =
              Map.of(
                  "spans",
                  spans.subList(0, Math.min(200, spans.size())),
                  "total",
                  spans.size(),
                  "truncated",
                  spans.size() > 200);
        }
        case "read_learning_material" -> {
          keys(args, Set.of("artifactId"));
          value = artifacts.get(owner, (String) args.get("artifactId"));
        }
        default -> throw new IllegalArgumentException("Unknown tool");
      }
      String text = codec.json(value);
      if (text.length() > 100000)
        throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "资料过长，请用课程检索缩小范围");
      return Map.of("content", List.of(Map.of("type", "text", "text", text)), "isError", false);
    } catch (ResponseStatusException e) {
      return Map.of(
          "content",
          List.of(
              Map.of(
                  "type",
                  "text",
                  "text",
                  e.getStatusCode().value() == 404 ? "资料不存在或无权访问" : String.valueOf(e.getReason()))),
          "isError",
          true);
    }
  }

  private void keys(Map<String, Object> args, Set<String> required) {
    if (!args.keySet().equals(required)
        || args.values().stream().anyMatch(v -> !(v instanceof String s) || s.isBlank()))
      throw new IllegalArgumentException("Tool arguments do not match schema");
  }

  private static Map<String, Object> string() {
    return Map.of("type", "string");
  }

  private static Map<String, Object> tool(
      String name, String description, Object properties, Object required) {
    return Map.of(
        "name",
        name,
        "description",
        description,
        "inputSchema",
        Map.of(
            "type",
            "object",
            "properties",
            properties,
            "required",
            required,
            "additionalProperties",
            false),
        "annotations",
        Map.of(
            "readOnlyHint",
            true,
            "destructiveHint",
            false,
            "idempotentHint",
            true,
            "openWorldHint",
            false));
  }

  @SuppressWarnings("unchecked")
  private Map<String, Object> cast(Object value) {
    if (!(value instanceof Map<?, ?>)) throw new IllegalArgumentException();
    return (Map<String, Object>) value;
  }

  private ResponseEntity<?> error(Object id, int code, String message) {
    var body = new LinkedHashMap<String, Object>();
    body.put("jsonrpc", "2.0");
    body.put("id", id);
    body.put("error", Map.of("code", code, "message", message));
    return ResponseEntity.ok(body);
  }
}
