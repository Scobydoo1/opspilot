package dev.opspilot.payments;

import jakarta.validation.Valid;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class PaymentController {

    private final PaymentRepository repository;
    private final ChaosService chaos;

    public PaymentController(PaymentRepository repository, ChaosService chaos) {
        this.repository = repository;
        this.chaos = chaos;
    }

    @PostMapping("/payments")
    @ResponseStatus(HttpStatus.CREATED)
    public PaymentResponse create(@Valid @RequestBody PaymentRequest request) {
        chaos.beforeBusinessRequest();
        String currency = chaos.isBuggy()
                ? request.currency().toUpperCase() // NPE when the client sent no currency
                : request.currency() == null ? "USD" : request.currency().toUpperCase();
        Payment saved = repository.save(new Payment(request.orderId(), request.amount(), "APPROVED", currency));
        return new PaymentResponse(saved.getId(), saved.getOrderId(), saved.getAmount(), saved.getStatus());
    }
}
