package dev.opspilot.payments;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;

class ChaosServiceTest {

    @Test
    void memoryTickAllocatesAndUpdatesGauge() {
        SimpleMeterRegistry registry = new SimpleMeterRegistry();
        ChaosSettings settings = new ChaosSettings();
        ChaosService chaos = new ChaosService(settings, new Metrics(registry));
        settings.setMemoryMbPerMin(120); // 2 MiB per 1 s tick
        chaos.memoryTick();
        chaos.memoryTick();
        assertThat(chaos.allocatedBytes()).isEqualTo(4L * 1024 * 1024);
        assertThat(registry.get("chaos.memory.allocated.bytes").gauge().value())
                .isEqualTo(4.0 * 1024 * 1024);
    }

    @Test
    void noAllocationWhenDisabled() {
        ChaosService chaos = new ChaosService(new ChaosSettings(), new Metrics(new SimpleMeterRegistry()));
        chaos.memoryTick();
        assertThat(chaos.allocatedBytes()).isZero();
    }
}
