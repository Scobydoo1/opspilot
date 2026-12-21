import os
from dataclasses import dataclass

SERVICE = "gateway"


@dataclass
class Settings:
    service: str = SERVICE
    version: str = "dev"
    orders_url: str = "http://orders:8001"
    log_level: str = "INFO"
    chaos_latency_ms: int = 0
    chaos_error_rate: float = 0.0
    chaos_memory_mb_per_min: int = 0
    app_variant: str = "stable"
    otel_endpoint: str = ""
    otel_service_name: str = SERVICE

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        return cls(
            version=e("APP_VERSION", "dev"),
            orders_url=e("ORDERS_URL", "http://orders:8001").rstrip("/"),
            log_level=e("LOG_LEVEL", "INFO").upper(),
            chaos_latency_ms=int(e("PROCESSING_DELAY_MS", "0") or 0),
            chaos_error_rate=float(e("CHAOS_ERROR_RATE", "0") or 0),
            chaos_memory_mb_per_min=int(e("CACHE_GROWTH_MB_PER_MIN", "0") or 0),
            app_variant=e("APP_VARIANT", "stable"),
            otel_endpoint=e("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
            otel_service_name=e("OTEL_SERVICE_NAME", SERVICE),
        )
