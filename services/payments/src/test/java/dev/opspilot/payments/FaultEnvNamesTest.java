package dev.opspilot.payments;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.TestPropertySource;

/** The fault knobs are read from env vars whose names do not give the fault away. */
@SpringBootTest
@ActiveProfiles("test")
@TestPropertySource(properties = {"PROCESSING_DELAY_MS=250", "CACHE_GROWTH_MB_PER_MIN=1"})
class FaultEnvNamesTest {

    @Autowired ChaosSettings settings;

    @Test
    void neutralEnvNamesSetTheKnobs() {
        assertThat(settings.getLatencyMs()).isEqualTo(250);
        assertThat(settings.getMemoryMbPerMin()).isEqualTo(1);
    }
}
