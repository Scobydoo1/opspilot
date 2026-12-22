package dev.opspilot.payments;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.classic.spi.IThrowableProxy;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.json.JsonMapper;
import java.util.LinkedHashMap;
import java.util.Map;
import org.slf4j.event.KeyValuePair;
import org.springframework.boot.logging.structured.StructuredLogFormatter;

/** One JSON object per line with the keys every OpsPilot service logs. */
public class JsonLogFormatter implements StructuredLogFormatter<ILoggingEvent> {

    /** MDC keys copied into the line: ours, then the ones the OpenTelemetry Java agent sets. */
    private static final String[] MDC_KEYS = {RequestIdFilter.MDC_KEY, "trace_id", "span_id"};

    private final ObjectMapper mapper = new JsonMapper();

    @Override
    public String format(ILoggingEvent event) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ts", event.getInstant().toString());
        out.put("level", event.getLevel() == Level.WARN ? "WARNING" : event.getLevel().toString());
        out.put("service", Metrics.SERVICE);
        out.put("msg", event.getFormattedMessage());
        Map<String, String> mdc = event.getMDCPropertyMap();
        for (String key : MDC_KEYS) {
            String value = mdc.get(key);
            if (value != null) {
                out.put(key, value);
            }
        }
        if (event.getKeyValuePairs() != null) {
            for (KeyValuePair kv : event.getKeyValuePairs()) {
                out.put(kv.key, kv.value);
            }
        }
        IThrowableProxy t = event.getThrowableProxy();
        if (t != null && !out.containsKey("error")) {
            String cls = t.getClassName();
            out.put("error", cls.substring(cls.lastIndexOf('.') + 1) + ": " + t.getMessage());
        }
        try {
            return mapper.writeValueAsString(out) + "\n";
        } catch (JacksonException e) {
            return "{\"level\":\"ERROR\",\"service\":\"payments\",\"msg\":\"log formatting failed\"}\n";
        }
    }
}
