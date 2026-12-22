package dev.opspilot.payments;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import java.util.List;
import org.slf4j.LoggerFactory;

/** Captures root-logger events for assertions. */
final class LogCapture implements AutoCloseable {

    private final Logger root = (Logger) LoggerFactory.getLogger(Logger.ROOT_LOGGER_NAME);
    private final ListAppender<ILoggingEvent> appender = new ListAppender<>();

    LogCapture() {
        appender.start();
        root.addAppender(appender);
    }

    /** The "error" key-value of the first ERROR event with this message, or null if none. */
    String errorOf(String msg) {
        List<ILoggingEvent> events = List.copyOf(appender.list);
        return events.stream()
                .filter(e -> e.getLevel() == Level.ERROR && msg.equals(e.getFormattedMessage()))
                .findFirst()
                .map(e -> e.getKeyValuePairs().stream().filter(kv -> kv.key.equals("error"))
                        .map(kv -> String.valueOf(kv.value)).findFirst().orElse(""))
                .orElse(null);
    }

    /** The given key-value of the last event with this message, or null if there is none. */
    String valueOf(String msg, String key) {
        List<ILoggingEvent> events = List.copyOf(appender.list);
        String found = null;
        for (ILoggingEvent e : events) {
            if (msg.equals(e.getFormattedMessage()) && e.getKeyValuePairs() != null) {
                found = e.getKeyValuePairs().stream().filter(kv -> kv.key.equals(key))
                        .map(kv -> String.valueOf(kv.value)).findFirst().orElse(found);
            }
        }
        return found;
    }

    @Override
    public void close() {
        root.detachAppender(appender);
    }
}
