import os
from dataclasses import dataclass

SERVICE = "orders"


@dataclass
class Settings:
    service: str = SERVICE
    version: str = "dev"
    payments_url: str = "http://payments:8002"
    database_url: str = ""
    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "orders"
    db_user: str = "orders"
    db_password: str = ""
    db_pool_size: int = 5
    db_startup_timeout_s: float = 20
    log_level: str = "INFO"
    chaos_latency_ms: int = 0
    chaos_error_rate: float = 0.0
    chaos_memory_mb_per_min: int = 0
    app_variant: str = "stable"
    # uvicorn turns SystemExit in lifespan into exit code 3; hard exit keeps the spec's code 1.
    hard_exit: bool = True
    otel_endpoint: str = ""
    otel_service_name: str = SERVICE

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        return cls(
            version=e("APP_VERSION", "dev"),
            payments_url=e("PAYMENTS_URL", "http://payments:8002").rstrip("/"),
            database_url=e("DATABASE_URL", ""),
            db_host=e("DB_HOST", "postgres"),
            db_port=int(e("DB_PORT", "5432") or 5432),
            db_name=e("DB_NAME", "orders"),
            db_user=e("DB_USER", "orders"),
            db_password=e("DB_PASSWORD", ""),
            db_pool_size=int(e("DB_POOL_SIZE", "5") or 5),
            db_startup_timeout_s=float(e("DB_STARTUP_TIMEOUT_S", "20") or 20),
            log_level=e("LOG_LEVEL", "INFO").upper(),
            chaos_latency_ms=int(e("PROCESSING_DELAY_MS", "0") or 0),
            chaos_error_rate=float(e("CHAOS_ERROR_RATE", "0") or 0),
            chaos_memory_mb_per_min=int(e("CACHE_GROWTH_MB_PER_MIN", "0") or 0),
            app_variant=e("APP_VARIANT", "stable"),
            otel_endpoint=e("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
            otel_service_name=e("OTEL_SERVICE_NAME", SERVICE),
        )
