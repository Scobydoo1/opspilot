package dev.opspilot.payments;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import java.time.Duration;
import java.util.function.Supplier;
import org.springframework.stereotype.Component;

/** Meter definitions; Prometheus names must match the Python services. */
@Component
public class Metrics {

    static final String SERVICE = "payments";

    private static final Duration[] BUCKETS = {
        Duration.ofNanos(5_000_000), Duration.ofMillis(10), Duration.ofMillis(25), Duration.ofMillis(50),
        Duration.ofMillis(100), Duration.ofMillis(250), Duration.ofMillis(500), Duration.ofSeconds(1),
        Duration.ofMillis(2500), Duration.ofSeconds(5), Duration.ofSeconds(10)
    };

    private final MeterRegistry registry;
    private final Counter dbErrors;

    public Metrics(MeterRegistry registry) {
        this.registry = registry;
        this.dbErrors = Counter.builder("db.connection.errors").tag("service", SERVICE).register(registry);
    }

    public void recordRequest(String method, String path, int status, double seconds) {
        Counter.builder("http.requests")
                .tag("service", SERVICE).tag("method", method).tag("path", path)
                .tag("status", String.valueOf(status))
                .register(registry).increment();
        Timer.builder("http.request.duration")
                .tag("service", SERVICE).tag("method", method).tag("path", path)
                .serviceLevelObjectives(BUCKETS)
                .register(registry)
                .record(Duration.ofNanos((long) (seconds * 1e9)));
    }

    public void dbConnectionError() {
        dbErrors.increment();
    }

    public void registerCacheGauge(Supplier<Number> bytes) {
        Gauge.builder("app.cache.bytes", bytes).description("Bytes held by the in-process cache")
                .tag("service", SERVICE).register(registry);
    }
}
