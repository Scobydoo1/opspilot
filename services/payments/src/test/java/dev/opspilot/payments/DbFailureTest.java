package dev.opspilot.payments;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import io.micrometer.core.instrument.MeterRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.http.MediaType;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest
@AutoConfigureMockMvc
@ActiveProfiles("test")
class DbFailureTest {

    @Autowired MockMvc mvc;
    @Autowired MeterRegistry registry;
    @MockitoBean PaymentRepository repository;

    @Test
    void runtimeDbFailureGives503AndCountsError() throws Exception {
        when(repository.save(any())).thenThrow(new DataAccessResourceFailureException("connection refused"));
        double before = registry.get("db.connection.errors").counter().count();
        try (LogCapture logs = new LogCapture()) {
            mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON)
                            .content("{\"order_id\": 1, \"amount\": 5}"))
                    .andExpect(status().isServiceUnavailable())
                    .andExpect(jsonPath("$.detail").value("database unavailable"));
            assertThat(logs.errorOf("database connection failed")).contains("connection refused");
        }
        assertThat(registry.get("db.connection.errors").counter().count()).isEqualTo(before + 1);
    }
}
