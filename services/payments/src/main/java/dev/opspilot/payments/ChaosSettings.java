package dev.opspilot.payments;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

/** Fault-injection knobs, read from env at startup; mutable so tests can flip them. */
@Component
@ConfigurationProperties(prefix = "chaos")
public class ChaosSettings {

    private volatile int latencyMs = 0;
    private volatile double errorRate = 0;
    private volatile int memoryMbPerMin = 0;
    private volatile String variant = "stable";

    public int getLatencyMs() { return latencyMs; }
    public void setLatencyMs(int latencyMs) { this.latencyMs = latencyMs; }
    public double getErrorRate() { return errorRate; }
    public void setErrorRate(double errorRate) { this.errorRate = errorRate; }
    public int getMemoryMbPerMin() { return memoryMbPerMin; }
    public void setMemoryMbPerMin(int memoryMbPerMin) { this.memoryMbPerMin = memoryMbPerMin; }
    public String getVariant() { return variant; }
    public void setVariant(String variant) { this.variant = variant; }
}
