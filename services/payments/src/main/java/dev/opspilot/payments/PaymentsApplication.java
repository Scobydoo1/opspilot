package dev.opspilot.payments;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

@SpringBootApplication
@EnableScheduling
public class PaymentsApplication {

    private static final Logger log = LoggerFactory.getLogger(PaymentsApplication.class);

    public static void main(String[] args) {
        try {
            SpringApplication.run(PaymentsApplication.class, args);
        } catch (Throwable t) {
            // SpringApplication has already reported the failure; make the cause greppable
            // and exit non-zero so the orchestrator restarts the pod (CrashLoopBackOff).
            if (ApiExceptionHandler.isDbConnectionFailure(t)) {
                log.atError().addKeyValue("error", ApiExceptionHandler.describeRoot(t))
                        .log("database connection failed");
            } else {
                log.atError().addKeyValue("error", ApiExceptionHandler.describe(t)).log("startup failed");
            }
            System.exit(1);
        }
    }
}
