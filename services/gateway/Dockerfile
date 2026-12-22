# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Base images are pinned by digest (multi-arch index, resolved 2026-12-22); bump tag and digest together.
FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.15-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f
ARG APP_VARIANT=stable
ENV APP_VARIANT=$APP_VARIANT \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser
WORKDIR /app
COPY --from=builder /install /usr/local
COPY gateway_svc ./gateway_svc
USER 10001
EXPOSE 8000
# --no-access-log: the app writes its own JSON access line (uvicorn's plain-text one would break
# "one JSON object per line on stdout")
CMD ["uvicorn", "gateway_svc.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
