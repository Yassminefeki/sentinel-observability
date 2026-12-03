// Example k6 script: smoke test against the dashboard.
// Run: docker compose -f docker-compose.app.yml --profile bench run --rm k6 \
//        run --summary-export=/results/smoke-summary.json /scripts/smoke.js
import http from 'k6/http';
import { check, sleep } from 'k6';

const TARGET = __ENV.TARGET_URL || `http://${__ENV.YESMINE_TS_IP}:8501`;

export const options = {
  vus: 5,
  duration: '30s',
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<1000'],
  },
};

export default function () {
  const res = http.get(TARGET);
  check(res, { 'status is 200': (r) => r.status === 200 });
  sleep(1);
}
