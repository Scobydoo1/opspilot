#!/bin/bash
# Creates the application roles and databases. Runs once, on first start of an
# empty data directory (docker-entrypoint-initdb.d).
set -euo pipefail

: "${ORDERS_PASSWORD:?ORDERS_PASSWORD is required}"
: "${PAYMENTS_PASSWORD:?PAYMENTS_PASSWORD is required}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v orders_pw="$ORDERS_PASSWORD" -v payments_pw="$PAYMENTS_PASSWORD" <<'EOSQL'
CREATE ROLE orders LOGIN PASSWORD :'orders_pw';
CREATE ROLE payments LOGIN PASSWORD :'payments_pw';
CREATE DATABASE orders OWNER orders;
CREATE DATABASE payments OWNER payments;
EOSQL
