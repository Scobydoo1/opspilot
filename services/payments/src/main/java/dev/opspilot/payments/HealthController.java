package dev.opspilot.payments;

import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class HealthController {

    private final JdbcTemplate jdbc;
    private final String version;
    private final DbErrors dbErrors;

    public HealthController(JdbcTemplate jdbc, DbErrors dbErrors, @Value("${app.version:dev}") String version) {
        this.jdbc = jdbc;
        this.dbErrors = dbErrors;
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
            dbErrors.record(e);
            Map<String, String> body = new LinkedHashMap<>();
            body.put("status", "not ready");
            body.put("reason", String.valueOf(DbErrors.rootCause(e).getMessage()));
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).body(body);
        }
    }
}
