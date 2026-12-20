package dev.opspilot.payments;

public class PaymentProcessorException extends RuntimeException {
    public PaymentProcessorException(String message) {
        super(message);
    }
}
