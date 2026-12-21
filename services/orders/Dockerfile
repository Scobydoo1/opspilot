# syntax=docker/dockerfile:1
FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim
ARG APP_VARIANT=stable
ENV APP_VARIANT=$APP_VARIANT \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser
WORKDIR /app
COPY --from=builder /install /usr/local
COPY orders_svc ./orders_svc
USER 10001
EXPOSE 8001
# --no-access-log: the app writes its own JSON access line (uvicorn's plain-text one would break
# "one JSON object per line on stdout")
CMD ["uvicorn", "orders_svc.main:app", "--host", "0.0.0.0", "--port", "8001", "--no-access-log"]
