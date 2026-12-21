package dev.opspilot.payments;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;

class InProcessCacheTest {

    @Test
    void refreshRetainsMemoryAndUpdatesGauge() {
        SimpleMeterRegistry registry = new SimpleMeterRegistry();
        ChaosSettings settings = new ChaosSettings();
        InProcessCache cache = new InProcessCache(settings, new Metrics(registry));
        settings.setMemoryMbPerMin(120); // 2 MiB per 1 s tick
        cache.refresh();
        cache.refresh();
        assertThat(cache.heldBytes()).isEqualTo(4L * 1024 * 1024);
        assertThat(registry.get("app.cache.bytes").gauge().value())
                .isEqualTo(4.0 * 1024 * 1024);
    }

    @Test
    void noGrowthWhenDisabled() {
        InProcessCache cache = new InProcessCache(new ChaosSettings(), new Metrics(new SimpleMeterRegistry()));
        cache.refresh();
        assertThat(cache.heldBytes()).isZero();
    }
}
