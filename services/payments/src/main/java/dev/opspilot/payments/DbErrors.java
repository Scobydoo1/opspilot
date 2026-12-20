package dev.opspilot.payments;

import org.hibernate.exception.JDBCConnectionException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.stereotype.Component;
import org.springframework.transaction.CannotCreateTransactionException;

/** Single place that recognises, counts and logs database connection failures. */
@Component
public class DbErrors {

    private static final Logger log = LoggerFactory.getLogger(DbErrors.class);

    private final Metrics metrics;

    public DbErrors(Metrics metrics) {
        this.metrics = metrics;
    }

    public void record(Throwable t) {
        metrics.dbConnectionError();
        log.atError().addKeyValue("error", describeRoot(t)).log("database connection failed");
    }

    public static boolean isConnectionFailure(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause() == c ? null : c.getCause()) {
            if (c instanceof DataAccessResourceFailureException
                    || c instanceof CannotCreateTransactionException
                    || c instanceof CannotGetJdbcConnectionException
                    || c instanceof JDBCConnectionException
                    || c instanceof java.sql.SQLTransientConnectionException
                    || (c instanceof java.sql.SQLException se && se.getSQLState() != null
                            && (se.getSQLState().startsWith("08") || se.getSQLState().startsWith("53")))) {
                return true;
            }
        }
        return false;
    }

    public static Throwable rootCause(Throwable t) {
        Throwable c = t;
        while (c.getCause() != null && c.getCause() != c) {
            c = c.getCause();
        }
        return c;
    }

    public static String describe(Throwable t) {
        return t.getClass().getSimpleName() + ": " + t.getMessage();
    }

    public static String describeRoot(Throwable t) {
        return describe(rootCause(t));
    }
}
