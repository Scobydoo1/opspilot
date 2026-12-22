package dev.opspilot.payments;

import jakarta.validation.constraints.DecimalMax;
import jakarta.validation.constraints.DecimalMin;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import java.math.BigDecimal;

// The upper bound and the currency pattern keep a client from failing the insert
// (numeric(19,2), varchar(3)) and raising a 5xx alert with no fault injected.
public record PaymentRequest(
        @NotNull Long orderId,
        @NotNull @DecimalMin(value = "0", inclusive = false) @DecimalMax("1000000") BigDecimal amount,
        @Pattern(regexp = "[A-Za-z]{3}") String currency) {}
