package dev.opspilot.payments;

import com.zaxxer.hikari.HikariDataSource;
import org.springframework.beans.factory.config.BeanPostProcessor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * Makes the pool block for DB_STARTUP_TIMEOUT_S seconds at startup and then fail, so an
 * unreachable DB ends in exit code 1 (CrashLoopBackOff) instead of a half-alive pod.
 */
@Configuration(proxyBeanMethods = false)
public class HikariStartupConfig {

    @Bean
    static BeanPostProcessor hikariStartupTimeout(@Value("${db.startup-timeout-s:20}") long seconds) {
        return new BeanPostProcessor() {
            @Override
            public Object postProcessAfterInitialization(Object bean, String name) {
                if (bean instanceof HikariDataSource ds) {
                    ds.setInitializationFailTimeout(seconds * 1000);
                }
                return bean;
            }
        };
    }
}
