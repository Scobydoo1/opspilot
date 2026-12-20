// k6 load test: constant arrival rate of POST /orders through the gateway.
//   k6 run -e TARGET=http://localhost:8000 -e RATE=20 -e DURATION=2m loadtest/orders.js
// Writes a JSON summary (SUMMARY_FILE, default loadtest/summary.json) that
// `python -m evals.report ... --k6-summary loadtest/summary.json` reads for p95.
import http from "k6/http";
import { check } from "k6";

const TARGET = __ENV.TARGET || "http://gateway:8000";
const RATE = parseInt(__ENV.RATE || "20", 10);
const DURATION = __ENV.DURATION || "2m";

export const options = {
  scenarios: {
    orders: {
      executor: "constant-arrival-rate",
      rate: RATE,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: Math.max(10, RATE * 2),
      maxVUs: Math.max(50, RATE * 10),
    },
  },
  summaryTrendStats: ["avg", "med", "p(90)", "p(95)", "p(99)", "max"],
};

export default function () {
  const body = JSON.stringify({ item: `widget-${__ITER % 5}`, amount: 19.99 });
  const res = http.post(`${TARGET}/orders`, body, {
    headers: { "Content-Type": "application/json" },
    timeout: "10s",
  });
  check(res, { "status is 201": (r) => r.status === 201 });
}

export function handleSummary(data) {
  const file = __ENV.SUMMARY_FILE || "loadtest/summary.json";
  return {
    [file]: JSON.stringify(data, null, 1),
    stdout: `p95=${data.metrics.http_req_duration.values["p(95)"].toFixed(0)}ms ` +
            `rate=${data.metrics.http_reqs.values.rate.toFixed(1)}/s ` +
            `failed=${(100 * data.metrics.http_req_failed.values.rate).toFixed(2)}%\n`,
  };
}
