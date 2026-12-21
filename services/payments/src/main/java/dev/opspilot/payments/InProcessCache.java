package dev.opspilot.payments;

import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

/**
 * Memory-leak fault (CACHE_GROWTH_MB_PER_MIN): a cache that only grows. The
 * class and method names show up in the scheduled-task metrics and spans, so
 * they read like a real service's, not like the fault.
 *
 * <p>The chunks are direct (off-heap) buffers. A full heap would only make
 * {@code new byte[]} throw OutOfMemoryError inside the scheduled task, which
 * Spring logs and swallows, so the JVM could stay up in a GC storm. Off-heap
 * memory is capped by -XX:MaxDirectMemorySize (1g in the Dockerfile), above
 * the 512Mi container limit, so the kernel OOM-kills the container first.
 */
@Service
public class InProcessCache {

    private static final int CHUNK = 1024 * 1024;
    private static final int PAGE = 4096;

    private final ChaosSettings settings;
    private final List<ByteBuffer> retained = new ArrayList<>();
    private final AtomicLong held = new AtomicLong();
    private double carryMb = 0;

    public InProcessCache(ChaosSettings settings, Metrics metrics) {
        this.settings = settings;
        metrics.registerCacheGauge(held::get);
    }

    public long heldBytes() {
        return held.get();
    }

    synchronized List<ByteBuffer> retainedBuffers() {
        return Collections.unmodifiableList(new ArrayList<>(retained));
    }

    @Scheduled(fixedRate = 1000)
    public synchronized void refresh() {
        int perMin = settings.getMemoryMbPerMin();
        if (perMin <= 0) {
            return;
        }
        carryMb += perMin / 60.0;
        while (carryMb >= 1.0) {
            ByteBuffer chunk = ByteBuffer.allocateDirect(CHUNK);
            for (int i = 0; i < CHUNK; i += PAGE) {
                chunk.put(i, (byte) 1); // write every page so the memory is really resident
            }
            retained.add(chunk);
            held.addAndGet(CHUNK);
            carryMb -= 1.0;
        }
    }
}
