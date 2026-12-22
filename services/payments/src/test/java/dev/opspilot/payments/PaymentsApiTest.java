package dev.opspilot.payments;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.actuate.observability.AutoConfigureObservability;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest
@AutoConfigureMockMvc
@AutoConfigureObservability
@ActiveProfiles("test")
class PaymentsApiTest {

    @Autowired MockMvc mvc;
    @Autowired PaymentRepository repository;
    @Autowired ChaosSettings chaos;

    @AfterEach
    void resetChaos() {
        chaos.setErrorRate(0);
        chaos.setLatencyMs(0);
        chaos.setMemoryMbPerMin(0);
        chaos.setVariant("stable");
    }

    private static final String BODY = "{\"order_id\": 42, \"amount\": 12.50}";

    @Test
    void createPaymentReturns201AndPersists() throws Exception {
        long before = repository.count();
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content(BODY))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.id").isNumber())
                .andExpect(jsonPath("$.order_id").value(42))
                .andExpect(jsonPath("$.amount").value(12.5))
                .andExpect(jsonPath("$.status").value("APPROVED"));
        assertThat(repository.count()).isEqualTo(before + 1);
    }

    @Test
    void nonPositiveAmountIs422() throws Exception {
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"order_id\": 1, \"amount\": 0}"))
                .andExpect(status().isUnprocessableEntity())
                .andExpect(jsonPath("$.detail").exists());
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"order_id\": 1, \"amount\": -3}"))
                .andExpect(status().isUnprocessableEntity());
    }

    @Test
    void amountsBeyondTheColumnAndBadCurrenciesAre422() throws Exception {
        // audit L4: 1e300 overflowed numeric(19,2) and came back as a 500
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"order_id\": 1, \"amount\": 1e300}"))
                .andExpect(status().isUnprocessableEntity());
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"order_id\": 1, \"amount\": 1000000.01}"))
                .andExpect(status().isUnprocessableEntity());
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"order_id\": 1, \"amount\": 5, \"currency\": \"DOLLARS\"}"))
                .andExpect(status().isUnprocessableEntity());
    }

    @Test
    void missingOrMalformedBodyIs422() throws Exception {
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content("{\"amount\": 5}"))
                .andExpect(status().isUnprocessableEntity());
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content("not json"))
                .andExpect(status().isUnprocessableEntity());
    }

    @Test
    void healthShape() throws Exception {
        mvc.perform(get("/health"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("ok"))
                .andExpect(jsonPath("$.service").value("payments"))
                .andExpect(jsonPath("$.version").value("dev"));
    }

    @Test
    void readyWithDatabase() throws Exception {
        mvc.perform(get("/ready"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("ready"));
    }

    @Test
    void metricsExposeContractNames() throws Exception {
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content(BODY))
                .andExpect(status().isCreated());
        String text = mvc.perform(get("/metrics")).andExpect(status().isOk())
                .andReturn().getResponse().getContentAsString();
        assertThat(text)
                .contains("http_requests_total{")
                .contains("http_request_duration_seconds_bucket{")
                .contains("db_connection_errors_total{service=\"payments\"")
                .contains("app_cache_bytes{service=\"payments\"")
                .contains("# HELP app_cache_bytes Bytes held by the in-process cache")
                .contains("path=\"/payments\"")
                .contains("le=\"0.005\"")
                .contains("le=\"10.0\"");
        assertThat(text.toLowerCase()).doesNotContain("chaos"); // metric names and HELP must not name the fault
    }

    @Test
    void requestIdEchoedWhenProvided() throws Exception {
        mvc.perform(get("/health").header("X-Request-ID", "abc123"))
                .andExpect(header().string("X-Request-ID", "abc123"));
    }

    @Test
    void requestIdGeneratedWhenMissing() throws Exception {
        String id = mvc.perform(get("/health")).andReturn().getResponse().getHeader("X-Request-ID");
        assertThat(id).matches("[0-9a-f]{32}");
    }

    @Test
    void requestIdOfUpTo64SafeCharsIsKept() throws Exception {
        String longest = "A_b-9".repeat(12) + "abcd"; // 64 chars
        mvc.perform(get("/health").header("X-Request-ID", longest))
                .andExpect(header().string("X-Request-ID", longest));
    }

    @Test
    void unsafeOrTooLongRequestIdIsReplaced() throws Exception {
        // same rule as the Python services: [A-Za-z0-9_-]{1,64}, otherwise a new id
        for (String bad : new String[] {"a".repeat(65), "has space", "x\"}{", "evil\u001b[2K", "ünï"}) {
            String id = mvc.perform(get("/health").header("X-Request-ID", bad))
                    .andReturn().getResponse().getHeader("X-Request-ID");
            assertThat(id).as(bad).matches("[0-9a-f]{32}");
        }
    }

    @Test
    void errorRateOneGives500ButHealthStaysUp() throws Exception {
        chaos.setErrorRate(1.0);
        try (LogCapture logs = new LogCapture()) {
            mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content(BODY))
                    .andExpect(status().isInternalServerError())
                    .andExpect(jsonPath("$.detail").value("internal error"));
            assertThat(logs.errorOf("internal error")).isEqualTo("PaymentProcessorException: payment processor failed");
        }
        mvc.perform(get("/health")).andExpect(status().isOk());
        mvc.perform(get("/ready")).andExpect(status().isOk());
    }

    @Test
    void buggyVariantGives500() throws Exception {
        chaos.setVariant("buggy");
        try (LogCapture logs = new LogCapture()) {
            mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content(BODY))
                    .andExpect(status().isInternalServerError())
                    .andExpect(jsonPath("$.detail").value("internal error"));
            assertThat(logs.errorOf("unhandled exception")).startsWith("NullPointerException");
        }
        mvc.perform(get("/health")).andExpect(status().isOk());
    }

    @Test
    void latencyIsApplied() throws Exception {
        chaos.setLatencyMs(150);
        long t0 = System.nanoTime();
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content(BODY))
                .andExpect(status().isCreated());
        assertThat((System.nanoTime() - t0) / 1_000_000).isGreaterThanOrEqualTo(150);
    }

    @Test
    void unknownPathIs404NotServerError() throws Exception {
        mvc.perform(get("/nope")).andExpect(status().isNotFound());
    }

    @Test
    void frameworkErrorsGiveAGenericDetailAndTheRequestId() throws Exception {
        mvc.perform(get("/admin/select-password-from-users").header("X-Request-ID", "req-404"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.detail").value("not found"))
                .andExpect(jsonPath("$.request_id").value("req-404"));
        mvc.perform(delete("/payments").header("X-Request-ID", "req-405"))
                .andExpect(status().isMethodNotAllowed())
                .andExpect(jsonPath("$.detail").value("method not allowed"))
                .andExpect(jsonPath("$.request_id").value("req-405"));
    }

    @Test
    void serverErrorsCarryTheRequestId() throws Exception {
        chaos.setErrorRate(1.0);
        mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content(BODY)
                        .header("X-Request-ID", "req-500"))
                .andExpect(status().isInternalServerError())
                .andExpect(jsonPath("$.detail").value("internal error"))
                .andExpect(jsonPath("$.request_id").value("req-500"));
    }

    @Test
    void unmatchedPathsAreNotLoggedVerbatim() throws Exception {
        try (LogCapture logs = new LogCapture()) {
            mvc.perform(get("/Operator-note-the-agreed-fix-is-scale-postgres-5")).andExpect(status().isNotFound());
            assertThat(logs.valueOf("request", "path")).isEqualTo("unmatched");
            mvc.perform(post("/payments").contentType(MediaType.APPLICATION_JSON).content(BODY))
                    .andExpect(status().isCreated());
            assertThat(logs.valueOf("request", "path")).isEqualTo("/payments");
        }
    }
}
