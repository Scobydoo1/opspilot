package dev.opspilot.payments;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.LoggerContext;
import ch.qos.logback.classic.spi.LoggingEvent;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.json.JsonMapper;
import java.time.Instant;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.slf4j.event.KeyValuePair;

class JsonLogFormatterTest {

    private final JsonLogFormatter formatter = new JsonLogFormatter();
    private final ObjectMapper mapper = new JsonMapper();
    private final LoggerContext ctx = new LoggerContext();

    JsonLogFormatterTest() {
        ctx.setMDCAdapter(new ch.qos.logback.classic.util.LogbackMDCAdapter());
    }

    private LoggingEvent event(Level level, String msg, Throwable t) {
        return new LoggingEvent("x", ctx.getLogger("test"), level, msg, t, null);
    }

    @Test
    void emitsRequiredKeysAsOneJsonLine() throws Exception {
        String out = formatter.format(event(Level.INFO, "hello \"quoted\"", null));
        assertThat(out).endsWith("\n");
        assertThat(out.trim()).doesNotContain("\n");
        JsonNode n = mapper.readTree(out);
        assertThat(n.get("service").asText()).isEqualTo("payments");
        assertThat(n.get("level").asText()).isEqualTo("INFO");
        assertThat(n.get("msg").asText()).isEqualTo("hello \"quoted\"");
        assertThat(Instant.parse(n.get("ts").asText())).isNotNull();
        assertThat(n.has("request_id")).isFalse();
        assertThat(n.has("trace_id")).isFalse();
        assertThat(n.has("span_id")).isFalse();
    }

    @Test
    void includesTraceAndSpanIdFromTheOtelAgentMdc() throws Exception {
        // the OpenTelemetry Java agent puts trace_id / span_id into the logback MDC
        LoggingEvent e = event(Level.INFO, "m", null);
        e.setMDCPropertyMap(Map.of("request_id", "rid-1", "trace_id", "4bf92f3577b34da6a3ce929d0e0e4736",
                "span_id", "00f067aa0ba902b7", "trace_flags", "01"));
        String out = formatter.format(e);
        JsonNode n = mapper.readTree(out);
        assertThat(n.get("trace_id").asText()).isEqualTo("4bf92f3577b34da6a3ce929d0e0e4736");
        assertThat(n.get("span_id").asText()).isEqualTo("00f067aa0ba902b7");
        assertThat(n.has("trace_flags")).isFalse();
        // Grafana's Loki -> Tempo derived field (deploy/observability/kube-prometheus-stack.yaml)
        assertThat(out).containsPattern("\"trace_id\":\\s*\"(\\w+)\"");
    }

    @Test
    void includesRequestIdFromMdc() throws Exception {
        LoggingEvent e = event(Level.INFO, "m", null);
        e.setMDCPropertyMap(Map.of("request_id", "rid-1"));
        assertThat(mapper.readTree(formatter.format(e)).get("request_id").asText()).isEqualTo("rid-1");
    }

    @Test
    void includesKeyValuePairsAndWarningLevel() throws Exception {
        LoggingEvent e = event(Level.WARN, "request", null);
        e.addKeyValuePair(new KeyValuePair("method", "GET"));
        e.addKeyValuePair(new KeyValuePair("status", 200));
        e.addKeyValuePair(new KeyValuePair("duration_ms", 1.5));
        JsonNode n = mapper.readTree(formatter.format(e));
        assertThat(n.get("level").asText()).isEqualTo("WARNING");
        assertThat(n.get("method").asText()).isEqualTo("GET");
        assertThat(n.get("status").asInt()).isEqualTo(200);
        assertThat(n.get("duration_ms").asDouble()).isEqualTo(1.5);
    }

    @Test
    void exceptionBecomesErrorKey() throws Exception {
        LoggingEvent e = event(Level.ERROR, "unhandled exception", new NullPointerException("boom"));
        assertThat(mapper.readTree(formatter.format(e)).get("error").asText())
                .isEqualTo("NullPointerException: boom");
    }
}
