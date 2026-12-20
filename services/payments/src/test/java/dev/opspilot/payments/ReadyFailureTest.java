package dev.opspilot.payments;

import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("test")
class ReadyFailureTest {

    @Autowired MockMvc mvc;
    @MockitoBean JdbcTemplate jdbc;
    @Autowired io.micrometer.core.instrument.MeterRegistry registry;

    @Test
    void readyIs503WhenDbDown() throws Exception {
        when(jdbc.queryForObject(anyString(), eq(Integer.class)))
                .thenThrow(new DataAccessResourceFailureException("connection refused"));
        mvc.perform(get("/ready"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(jsonPath("$.status").value("not ready"))
                .andExpect(jsonPath("$.reason").value(org.hamcrest.Matchers.containsString("connection refused")));
    }

    @Test
    void readyFailureIncrementsDbErrorCounter() throws Exception {
        when(jdbc.queryForObject(anyString(), eq(Integer.class)))
                .thenThrow(new DataAccessResourceFailureException("connection refused"));
        double before = registry.get("db.connection.errors").counter().count();
        try (LogCapture logs = new LogCapture()) {
            mvc.perform(get("/ready")).andExpect(status().isServiceUnavailable());
            org.assertj.core.api.Assertions.assertThat(logs.errorOf("database connection failed"))
                    .contains("connection refused");
        }
        org.assertj.core.api.Assertions.assertThat(registry.get("db.connection.errors").counter().count())
                .isEqualTo(before + 1);
    }

    @Test
    void healthDoesNotTouchDb() throws Exception {
        when(jdbc.queryForObject(anyString(), eq(Integer.class)))
                .thenThrow(new DataAccessResourceFailureException("connection refused"));
        mvc.perform(get("/health")).andExpect(status().isOk());
    }
}
