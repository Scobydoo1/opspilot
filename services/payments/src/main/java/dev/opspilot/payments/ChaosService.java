package dev.opspilot.payments;

import java.util.concurrent.ThreadLocalRandom;
import org.springframework.stereotype.Service;

@Service
public class ChaosService {

    private final ChaosSettings settings;

    public ChaosService(ChaosSettings settings) {
        this.settings = settings;
    }

    public boolean isBuggy() {
        return "buggy".equalsIgnoreCase(settings.getVariant());
    }

    /** Latency then random failure; only called from business endpoints. */
    public void beforeBusinessRequest() {
        int latency = settings.getLatencyMs();
        if (latency > 0) {
            try {
                Thread.sleep(latency);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        double rate = settings.getErrorRate();
        if (rate > 0 && ThreadLocalRandom.current().nextDouble() < rate) {
            throw new PaymentProcessorException("payment processor failed");
        }
    }
}
