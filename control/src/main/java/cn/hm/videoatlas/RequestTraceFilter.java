package cn.hm.videoatlas;

import jakarta.servlet.*;
import jakarta.servlet.http.*;
import java.io.IOException;
import java.util.Set;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 20)
public class RequestTraceFilter extends OncePerRequestFilter {
  private final TraceService traces;

  public RequestTraceFilter(TraceService traces) {
    this.traces = traces;
  }

  @Override
  protected boolean shouldNotFilter(HttpServletRequest request) {
    String path = request.getRequestURI();
    return !Set.of("POST", "PUT", "DELETE").contains(request.getMethod())
        || !(path.startsWith("/api/")
            || path.startsWith("/internal/budget/")
            || path.matches("/internal/jobs/[^/]+/(complete|fail)"));
  }

  @Override
  protected void doFilterInternal(
      HttpServletRequest request, HttpServletResponse response, FilterChain chain)
      throws ServletException, IOException {
    String route = request.getRequestURI().replaceAll("/[0-9a-f-]{36}(?=/|$)", "/{id}");
    try (var span =
        traces.start(request.getMethod() + " " + route, request.getHeader("traceparent"))) {
      span.span().setAttribute("http.request.method", request.getMethod());
      span.span().setAttribute("http.route", route);
      response.setHeader("X-Trace-Id", span.span().getSpanContext().getTraceId());
      try {
        chain.doFilter(request, response);
        span.span().setAttribute("http.response.status_code", response.getStatus());
        if (response.getStatus() >= 500)
          span.span().setStatus(io.opentelemetry.api.trace.StatusCode.ERROR);
      } catch (IOException | ServletException | RuntimeException e) {
        span.error(e);
        throw e;
      }
    }
  }
}
