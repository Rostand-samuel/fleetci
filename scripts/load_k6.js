import http from 'k6/http';
import { check, sleep } from 'k6';

export const options = {
  vus: 10,
  duration: '3m',
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
};

const TARGETS = [
  'http://192.168.56.11/process',
  'http://192.168.56.12/process',
  'http://192.168.56.13/process',
];

export default function () {
  const url = TARGETS[__ITER % TARGETS.length];
  const res = http.get(url, {
    headers: { 'X-Edge-Token': 'fleetci-runtime-secret-2026' },
    timeout: '2s',
  });
  check(res, { 'status 200': (r) => r.status === 200 });
  sleep(0.05);
}
