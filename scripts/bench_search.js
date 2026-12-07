import http from 'k6/http';
import { Counter, Trend } from 'k6/metrics';
import { scenario } from 'k6/execution';

const queries = JSON.parse(__ENV.BENCH_QUERIES);
const rate = Number(__ENV.BENCH_RATE);
const seconds = Number(__ENV.BENCH_SECONDS);
const ok = new Counter('search_ok');
const busy = new Counter('search_busy');
const failed = new Counter('search_failed');
const busyDuration = new Trend('busy_duration', true);

export const options = {
  discardResponseBodies: true,
  summaryTrendStats: ['p(95)'],
  scenarios: {
    searches: {
      executor: 'constant-arrival-rate',
      rate,
      timeUnit: '1s',
      duration: `${seconds}s`,
      preAllocatedVUs: rate,
      maxVUs: rate * 2,
      gracefulStop: '6s',
    },
  },
};

export default function () {
  const query = queries[scenario.iterationInTest % queries.length];
  const response = http.get(`${__ENV.BENCH_API}/search?q=${encodeURIComponent(query)}`, {
    timeout: '5s',
    redirects: 0,
    tags: { name: '/search' },
  });
  if (response.status === 200) {
    ok.add(1);
  } else if (response.status === 503) {
    busy.add(1);
    busyDuration.add(response.timings.duration);
  } else {
    failed.add(1);
  }
}

export function handleSummary(data) {
  const count = (name) => data.metrics[name]?.values.count ?? 0;
  const sent = count('http_reqs');
  const dropped = count('dropped_iterations');
  return { stdout: JSON.stringify({
    offered: sent + dropped,
    sent,
    ok: count('search_ok'),
    busy: count('search_busy'),
    other_errors: count('search_failed'),
    dropped,
    busy_client_p95_ms: data.metrics.busy_duration?.values['p(95)'] ?? null,
  }) + '\n' };
}
