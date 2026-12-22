package dev.opspilot.payments;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.context.request.WebRequest;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;

@RestControllerAdvice
public class ApiExceptionHandler extends ResponseEntityExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(ApiExceptionHandler.class);

    private final DbErrors dbErrors;

    public ApiExceptionHandler(DbErrors dbErrors) {
        this.dbErrors = dbErrors;
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<Object> handleAny(Exception ex) {
        if (DbErrors.isConnectionFailure(ex)) {
            dbErrors.record(ex);
            return detail(HttpStatus.SERVICE_UNAVAILABLE, "database unavailable");
        }
        if (ex instanceof PaymentProcessorException) {
            log.atError().addKeyValue("error", DbErrors.describe(ex)).log("internal error");
        } else {
            log.atError().addKeyValue("error", DbErrors.describe(ex)).log("unhandled exception");
        }
        return detail(HttpStatus.INTERNAL_SERVER_ERROR, "internal error");
    }

    @Override
    protected ResponseEntity<Object> handleMethodArgumentNotValid(
            MethodArgumentNotValidException ex, HttpHeaders headers, HttpStatusCode status, WebRequest request) {
        List<Map<String, String>> problems = new ArrayList<>();
        ex.getBindingResult().getFieldErrors().forEach(fe -> {
            Map<String, String> p = new LinkedHashMap<>();
            p.put("field", fe.getField());
            p.put("message", String.valueOf(fe.getDefaultMessage()));
            problems.add(p);
        });
        return ResponseEntity.unprocessableEntity().body(Map.of("detail", problems));
    }

    @Override
    protected ResponseEntity<Object> handleHttpMessageNotReadable(
            HttpMessageNotReadableException ex, HttpHeaders headers, HttpStatusCode status, WebRequest request) {
        return detail(HttpStatus.UNPROCESSABLE_ENTITY, "invalid request body");
    }

    /**
     * Spring's own errors (404, 405, 415, ...): the generic reason phrase, never the
     * exception text, which can carry the raw request path or internal details.
     */
    @Override
    protected ResponseEntity<Object> handleExceptionInternal(
            Exception ex, Object body, HttpHeaders headers, HttpStatusCode status, WebRequest request) {
        HttpStatus known = HttpStatus.resolve(status.value());
        String reason = known != null ? known.getReasonPhrase().toLowerCase(Locale.ROOT) : "error";
        return ResponseEntity.status(status).headers(headers).body(body(reason));
    }

    private static ResponseEntity<Object> detail(HttpStatus status, String message) {
        return ResponseEntity.status(status).body(body(message));
    }

    /** {"detail": message, "request_id": id}: the id lets a client's report be found in the logs. */
    private static Map<String, Object> body(String message) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("detail", message);
        String id = MDC.get(RequestIdFilter.MDC_KEY);
        if (id != null) {
            out.put("request_id", id);
        }
        return out;
    }
}
