package dev.opspilot.payments;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

/**
 * Memory-leak fault (CACHE_GROWTH_MB_PER_MIN): a cache that only grows. The
 * class and method names show up in the scheduled-task metrics and spans, so
 * they read like a real service's, not like the fault.
 */
@Service
public class InProcessCache {

    private static final int CHUNK = 1024 * 1024;

    private final ChaosSettings settings;
    private final List<byte[]> retained = new ArrayList<>();
    private final AtomicLong held = new AtomicLong();
    private double carryMb = 0;

    public InProcessCache(ChaosSettings settings, Metrics metrics) {
        this.settings = settings;
        metrics.registerCacheGauge(held::get);
    }

    public long heldBytes() {
        return held.get();
    }

    @Scheduled(fixedRate = 1000)
    public synchronized void refresh() {
        int perMin = settings.getMemoryMbPerMin();
        if (perMin <= 0) {
            return;
        }
        carryMb += perMin / 60.0;
        while (carryMb >= 1.0) {
            byte[] chunk = new byte[CHUNK];
            Arrays.fill(chunk, (byte) 1); // touch pages so the memory is really resident
            retained.add(chunk);
            held.addAndGet(CHUNK);
            carryMb -= 1.0;
        }
    }
}
