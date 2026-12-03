// E6 pipeline load test: drive the OpenTelemetry Demo with 10 / 50 / 100 virtual users and
// watch the Sentinel pipeline keep up (run benchmarks/pipeline_monitor.py on the data node
// at the same time; it records consumer lag and data freshness).
//   k6 run -e DEMO_URL=http://<YESMINE_TS_IP>:8080 --summary-export=/results/e6-demo.json \
//          /scripts/e6_pipeline.js
// Stages: 5 min at each level, with 1 min ramps (about 18 min in total).
import http from 'k6/http';
import { check, sleep } from 'k6';

const BASE = __ENV.DEMO_URL || `http://${__ENV.YESMINE_TS_IP}:8080`;
const HOLD = __ENV.HOLD || '5m';
const PRODUCTS = ['OLJCESPC7Z', '66VCHSJNUP', '1YMWWN1N4O', 'L9ECAV7KIM', '2ZYFJ3GM2N',
  '0PUK6V6EV0', 'LS4PSXUNUM', '9SIQT8TOJO', '6E92ZMYYFZ', 'HQTGWGPNH4'];

export const options = {
  stages: [
    { duration: '1m', target: 10 }, { duration: HOLD, target: 10 },
    { duration: '1m', target: 50 }, { duration: HOLD, target: 50 },
    { duration: '1m', target: 100 }, { duration: HOLD, target: 100 },
    { duration: '30s', target: 0 },
  ],
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

export default function () {
  const product = PRODUCTS[Math.floor(Math.random() * PRODUCTS.length)];
  const responses = [
    http.get(`${BASE}/`, { tags: { page: 'home' } }),
    http.get(`${BASE}/api/products`, { tags: { page: 'products' } }),
    http.get(`${BASE}/api/products/${product}`, { tags: { page: 'product' } }),
    http.get(`${BASE}/api/recommendations?productIds=${product}`, { tags: { page: 'recommendations' } }),
  ];
  responses.forEach((r) => check(r, { 'status < 500': (x) => x.status < 500 }));
  sleep(1);
}
