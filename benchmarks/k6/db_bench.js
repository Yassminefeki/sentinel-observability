// E1-E5 database comparison through the benchmark API (benchmarks/bench_api.py).
// One run = one experiment on one database:
//   k6 run -e EXP=e2 -e DB=redis -e VUS=20 -e DURATION=60s \
//          --summary-export=/results/e2-redis-20vu.json /scripts/db_bench.js
// benchmarks/run_benchmarks.sh runs every experiment x database x load level.
import http from 'k6/http';
import { check } from 'k6';

const BASE = __ENV.BENCH_URL || `http://${__ENV.NOUR_TS_IP}:8090`;
const EXP = (__ENV.EXP || 'e2').toLowerCase();
const DB = __ENV.DB || 'redis';
const N_SERVICES = 50;
const RARE = ['quasar', 'zephyr', 'obsidian', 'nebula', 'halcyon'];

export const options = {
  scenarios: {
    load: {
      executor: 'constant-vus',
      vus: Number(__ENV.VUS || 10),
      duration: __ENV.DURATION || '60s',
      gracefulStop: '5s',
    },
  },
  tags: { exp: EXP, db: DB },
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

function pad(n, w) { return String(n).padStart(w, '0'); }
function pick(arr) { return arr[Math.floor(Math.random() * arr.length)]; }

export default function () {
  let res;
  const svc = `bench-svc-${pad(Math.floor(Math.random() * N_SERVICES), 3)}`;
  switch (EXP) {
    case 'e1':
      res = http.post(`${BASE}/e1/${DB}`);
      break;
    case 'e2':
      res = http.get(`${BASE}/e2/${DB}?service=${svc}`);
      break;
    case 'e3':
      res = http.get(`${BASE}/e3/${DB}?service=${svc}&windows=120`);
      break;
    case 'e4': {
      // start from a deep layer so the upstream search is non-trivial
      const node = `bench-node-${5 - Math.floor(Math.random() * 2)}-${pad(Math.floor(Math.random() * 40), 2)}`;
      res = http.get(`${BASE}/e4/${DB}?service=${node}&depth=${__ENV.DEPTH || 3}`);
      break;
    }
    case 'e5': {
      // half rare terms (few hits), half two common terms (many hits)
      const q = Math.random() < 0.5 ? pick(RARE) : 'payment timeout';
      res = http.get(`${BASE}/e5/${DB}?q=${encodeURIComponent(q)}`);
      break;
    }
    default:
      throw new Error(`unknown EXP ${EXP}`);
  }
  check(res, { 'status 200': (r) => r.status === 200 });
}
