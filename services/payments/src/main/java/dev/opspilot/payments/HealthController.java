package dev.opspilot.payments;

import java.util.LinkedHashMap;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class HealthController {

    private static final Logger log = LoggerFactory.getLogger(HealthController.class);

    private final JdbcTemplate jdbc;
    private final String version;
    private final Metrics metrics;

    public HealthController(JdbcTemplate jdbc, Metrics metrics, @Value("${app.version:dev}") String version) {
        this.jdbc = jdbc;
        this.metrics = metrics;
        this.version = version;
    }

    @GetMapping("/health")
    public Map<String, String> health() {
        Map<String, String> body = new LinkedHashMap<>();
        body.put("status", "ok");
        body.put("service", "payments");
        body.put("version", version);
        return body;
    }

    @GetMapping("/ready")
    public ResponseEntity<Map<String, String>> ready() {
        try {
            jdbc.queryForObject("SELECT 1", Integer.class);
            return ResponseEntity.ok(Map.of("status", "ready"));
        } catch (Exception e) {
            metrics.dbConnectionError();
            log.atError().addKeyValue("error", ApiExceptionHandler.describeRoot(e))
                    .log("database connection failed");
            Map<String, String> body = new LinkedHashMap<>();
            body.put("status", "not ready");
            body.put("reason", String.valueOf(ApiExceptionHandler.rootCause(e).getMessage()));
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).body(body);
        }
    }
}
