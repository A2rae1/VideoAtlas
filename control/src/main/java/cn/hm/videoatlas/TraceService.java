package cn.hm.videoatlas;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.opentelemetry.api.common.*;
import io.opentelemetry.api.trace.*;
import io.opentelemetry.api.trace.propagation.W3CTraceContextPropagator;
import io.opentelemetry.context.Context;
import io.opentelemetry.context.propagation.TextMapGetter;
import io.opentelemetry.sdk.OpenTelemetrySdk;
import io.opentelemetry.sdk.common.CompletableResultCode;
import io.opentelemetry.sdk.resources.Resource;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.*;
import jakarta.annotation.PreDestroy;
import java.io.IOException;
import java.nio.file.*;
import java.util.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

/** Explicit SDK tracing; exports metadata only, without request bodies or credentials. */
@Service
public class TraceService {
  private final OpenTelemetrySdk sdk;
  private final Tracer tracer;
  private static final W3CTraceContextPropagator W3C = W3CTraceContextPropagator.getInstance();
  private static final TextMapGetter<Map<String, String>> GETTER =
      new TextMapGetter<>() {
        public Iterable<String> keys(Map<String, String> carrier) {
          return carrier.keySet();
        }

        public String get(Map<String, String> carrier, String key) {
          return carrier.get(key);
        }
      };

  public TraceService(@Value("${atlas.data}") String data, ObjectMapper mapper) throws IOException {
    var path = Path.of(data, "traces.jsonl").toAbsolutePath();
    Files.createDirectories(path.getParent());
    var provider =
        SdkTracerProvider.builder()
            .setResource(
                Resource.create(
                    Attributes.of(AttributeKey.stringKey("service.name"), "videoatlas-control")))
            .addSpanProcessor(
                SimpleSpanProcessor.create(
                    new SpanExporter() {
                      public synchronized CompletableResultCode export(Collection<SpanData> spans) {
                        try {
                          var lines = new StringBuilder();
                          for (var span : spans) {
                            var attrs = new LinkedHashMap<String, Object>();
                            span.getAttributes()
                                .forEach((key, value) -> attrs.put(key.getKey(), value));
                            lines
                                .append(
                                    mapper.writeValueAsString(
                                        Map.of(
                                            "service",
                                            "videoatlas-control",
                                            "trace_id",
                                            span.getTraceId(),
                                            "span_id",
                                            span.getSpanId(),
                                            "parent_span_id",
                                            span.getParentSpanId(),
                                            "name",
                                            span.getName(),
                                            "start_unix_nano",
                                            span.getStartEpochNanos(),
                                            "end_unix_nano",
                                            span.getEndEpochNanos(),
                                            "status",
                                            span.getStatus().getStatusCode().name(),
                                            "attributes",
                                            attrs)))
                                .append('\n');
                          }
                          Files.writeString(
                              path, lines, StandardOpenOption.CREATE, StandardOpenOption.APPEND);
                          return CompletableResultCode.ofSuccess();
                        } catch (IOException e) {
                          return CompletableResultCode.ofFailure();
                        }
                      }

                      public CompletableResultCode flush() {
                        return CompletableResultCode.ofSuccess();
                      }

                      public CompletableResultCode shutdown() {
                        return CompletableResultCode.ofSuccess();
                      }
                    }))
            .build();
    sdk = OpenTelemetrySdk.builder().setTracerProvider(provider).build();
    tracer = sdk.getTracer("videoatlas-control", "0.1.0");
  }

  public SpanScope start(String name, String parent) {
    Context context =
        parent == null
            ? Context.current()
            : W3C.extract(Context.root(), Map.of("traceparent", parent), GETTER);
    var span = tracer.spanBuilder(name).setParent(context).startSpan();
    return new SpanScope(span, span.makeCurrent());
  }

  public static String parent() {
    if (!Span.current().getSpanContext().isValid()) return null;
    var carrier = new HashMap<String, String>();
    W3C.inject(Context.current(), carrier, Map::put);
    return carrier.get("traceparent");
  }

  public record SpanScope(Span span, io.opentelemetry.context.Scope scope)
      implements AutoCloseable {
    public void close() {
      scope.close();
      span.end();
    }

    public void error(Exception error) {
      span.setAttribute("error.type", error.getClass().getSimpleName());
      span.setStatus(StatusCode.ERROR);
    }
  }

  @PreDestroy
  public void close() {
    sdk.close();
  }
}
