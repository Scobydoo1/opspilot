package dev.opspilot.payments;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.servlet.HandlerMapping;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE + 20)
public class AccessLogAndMetricsFilter extends OncePerRequestFilter {

    private static final Logger log = LoggerFactory.getLogger("access");

    private final Metrics metrics;

    public AccessLogAndMetricsFilter(Metrics metrics) {
        this.metrics = metrics;
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        long start = System.nanoTime();
        try {
            chain.doFilter(request, response);
        } finally {
            double seconds = (System.nanoTime() - start) / 1e9;
            Object pattern = request.getAttribute(HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE);
            // "/**" is the static-resource fallback that answers 404 for every unknown URL
            boolean matched = pattern != null && !"/**".equals(pattern.toString());
            boolean scrape = "/metrics".equals(request.getRequestURI());
            int status = response.getStatus();
            if (!scrape) {
                // Unmatched routes (404) share one label so random URLs cannot blow up cardinality.
                metrics.recordRequest(request.getMethod(), matched ? pattern.toString() : "unmatched", status, seconds);
            }
            // Only matched routes log their path (cut to 200 chars): an unmatched URL is
            // whatever a client typed, an easy way to plant text in the logs the agent reads.
            String uri = request.getRequestURI();
            String logged = matched ? uri.substring(0, Math.min(200, uri.length())) : "unmatched";  // same word as gateway and orders
            log.atInfo()
                    .addKeyValue("method", request.getMethod())
                    .addKeyValue("path", logged)
                    .addKeyValue("status", status)
                    .addKeyValue("duration_ms", Math.round(seconds * 1e6) / 1000.0)
                    .log("request");
        }
    }
}
