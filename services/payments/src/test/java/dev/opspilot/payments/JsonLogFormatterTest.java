package dev.opspilot.payments;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.LoggerContext;
import ch.qos.logback.classic.spi.LoggingEvent;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.time.Instant;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.slf4j.event.KeyValuePair;

class JsonLogFormatterTest {

    private final JsonLogFormatter formatter = new JsonLogFormatter();
    private final ObjectMapper mapper = new ObjectMapper();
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
