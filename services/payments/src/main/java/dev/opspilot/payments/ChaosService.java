package dev.opspilot.payments;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

@Service
public class ChaosService {

    private static final int CHUNK = 1024 * 1024;

    private final ChaosSettings settings;
    private final List<byte[]> retained = new ArrayList<>();
    private final AtomicLong allocated = new AtomicLong();
    private double carryMb = 0;

    public ChaosService(ChaosSettings settings, Metrics metrics) {
        this.settings = settings;
        metrics.registerMemoryGauge(allocated::get);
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

    public long allocatedBytes() {
        return allocated.get();
    }

    @Scheduled(fixedRate = 1000)
    public synchronized void memoryTick() {
        int perMin = settings.getMemoryMbPerMin();
        if (perMin <= 0) {
            return;
        }
        carryMb += perMin / 60.0;
        while (carryMb >= 1.0) {
            byte[] chunk = new byte[CHUNK];
            Arrays.fill(chunk, (byte) 1); // touch pages so the memory is really resident
            retained.add(chunk);
            allocated.addAndGet(CHUNK);
            carryMb -= 1.0;
        }
    }
}
