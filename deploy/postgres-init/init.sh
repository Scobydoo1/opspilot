#!/bin/bash
# Runs once, on first start of an empty Postgres data directory
# (docker-entrypoint-initdb.d). Creates the per-service roles and databases.
# Required env: ORDERS_PASSWORD, PAYMENTS_PASSWORD (POSTGRES_USER is set by the image).
set -euo pipefail

: "${ORDERS_PASSWORD:?ORDERS_PASSWORD must be set}"
: "${PAYMENTS_PASSWORD:?PAYMENTS_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v orders_pw="$ORDERS_PASSWORD" -v payments_pw="$PAYMENTS_PASSWORD" <<'EOSQL'
CREATE ROLE orders LOGIN PASSWORD :'orders_pw';
CREATE ROLE payments LOGIN PASSWORD :'payments_pw';
CREATE DATABASE orders OWNER orders;
CREATE DATABASE payments OWNER payments;
EOSQL
