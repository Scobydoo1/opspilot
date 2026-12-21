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
    void retainedMemoryIsOffHeapAndResident() {
        ChaosSettings settings = new ChaosSettings();
        InProcessCache cache = new InProcessCache(settings, new Metrics(new SimpleMeterRegistry()));
        settings.setMemoryMbPerMin(180); // 3 MiB per tick
        cache.refresh();
        assertThat(cache.retainedBuffers()).hasSize(3).allSatisfy(buf -> {
            // direct buffers live outside the heap: -XX:MaxDirectMemorySize (1g) is above the 512Mi container
            // limit, so the kernel OOM-kills the container before the JVM throws OutOfMemoryError
            assertThat(buf.isDirect()).isTrue();
            assertThat(buf.capacity()).isEqualTo(1024 * 1024);
            for (int page = 0; page < buf.capacity(); page += 4096) {
                assertThat(buf.get(page)).isEqualTo((byte) 1); // written, so the pages are resident
            }
        });
    }

    @Test
    void noGrowthWhenDisabled() {
        InProcessCache cache = new InProcessCache(new ChaosSettings(), new Metrics(new SimpleMeterRegistry()));
        cache.refresh();
        assertThat(cache.heldBytes()).isZero();
    }
}
