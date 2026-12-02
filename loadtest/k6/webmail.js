// ---------------------------------------------------------------------------
// k6 load test: realistic webmail users (Step 8).
//
// Each virtual user (VU) logs in once as alice, bob or carol, then loops over a
// user journey with think time: inbox -> read a mail -> (search | sent | contacts
// | compose+send) and occasionally logs out and back in.
//
//   PROFILE=smoke|load|stress   (default smoke)  - see PROFILES below
//   BASE_URL=https://nginx                         - through Nginx, on the monitoring network
//
// Run it with loadtest/run-k6.sh, which also streams the metrics to Prometheus.
// ---------------------------------------------------------------------------
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';

const BASE = __ENV.BASE_URL || 'https://nginx';
const PROFILE = __ENV.PROFILE || 'smoke';
const USERS = [['alice', 'alice123'], ['bob', 'bob123'], ['carol', 'carol123']];

const PROFILES = {
  // 2 users for 1 minute: does the script work, is the app up?
  smoke: { executor: 'constant-vus', vus: 2, duration: '1m' },
  // expected peak: 20 concurrent users for 5 minutes
  load: {
    executor: 'ramping-vus', startVUs: 0, gracefulRampDown: '30s',
    stages: [{ duration: '2m', target: 20 }, { duration: '5m', target: 20 },
             { duration: '1m', target: 0 }],
  },
  // find the breaking point: 20 -> 40 -> 60 users
  stress: {
    executor: 'ramping-vus', startVUs: 0, gracefulRampDown: '30s',
    stages: [{ duration: '2m', target: 20 }, { duration: '3m', target: 40 },
             { duration: '3m', target: 60 }, { duration: '2m', target: 0 }],
  },
};
if (!PROFILES[PROFILE]) throw new Error(`unknown PROFILE ${PROFILE}`);

export const options = {
  scenarios: { users: PROFILES[PROFILE] },
  insecureSkipTLSVerify: true,           // self-signed test certificate
  // No "url" tag: /mail/inbox/<uid> would create one time series per message.
  // Pages are grouped by the "name" tag set on every request below.
  systemTags: ['status', 'method', 'name', 'scenario', 'expected_response', 'check'],
  // Service-level objectives: k6 exits with code 99 if one is missed.
  thresholds: {
    http_req_failed: ['rate<0.01'],                     // < 1 % errors
    http_req_duration: ['p(95)<500'],                   // all pages: p95 < 500 ms
    'http_req_duration{name:inbox}': ['p(95)<800'],     // mailbox listing: p95 < 800 ms
    'http_req_duration{name:read}': ['p(95)<500'],
    'http_req_duration{name:sent}': ['p(95)<800'],
    'http_req_duration{name:search}': ['p(95)<800'],
    'http_req_duration{name:send}': ['p(95)<1000'],
    checks: ['rate>0.99'],
  },
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

const journeys = new Counter('webmail_journeys');       // completed user journeys
let loggedIn = false;                                   // module scope = per VU

const think = (min = 1, max = 3) => sleep(min + Math.random() * (max - min));
const csrf = (body) => ((body || '').match(/name="csrf_token" value="([^"]+)"/) || [])[1];
const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
const post = (path, form, name, referer) => http.post(`${BASE}${path}`, form, {
  // Flask-WTF checks that the Referer is our own origin over HTTPS
  headers: { Referer: `${BASE}${referer}` }, redirects: 0, tags: { name },
});

function login() {
  const [user, password] = USERS[(__VU - 1) % USERS.length];
  const page = http.get(`${BASE}/login`, { tags: { name: 'login_page' } });
  const res = post('/login', { csrf_token: csrf(page.body), username: user, password },
                   'login', '/login');
  if (res.status === 429) {                             // Nginx brute-force limit
    sleep(5);
    return false;
  }
  return check(res, { 'login: 302 redirect': (r) => r.status === 302 });
}

export default function () {
  if (!loggedIn) {
    loggedIn = login();
    if (!loggedIn) { sleep(2); return; }
    think();
  }

  const inbox = http.get(`${BASE}/mail/inbox`, { tags: { name: 'inbox' } });
  const inboxOk = check(inbox, {
    'inbox: 200': (r) => r.status === 200,
    'inbox: still logged in': (r) => r.url.includes('/mail/inbox'),
  });
  if (!inboxOk) { loggedIn = false; return; }
  think();

  const uids = [...inbox.body.matchAll(/href="\/mail\/inbox\/(\d+)"/g)].map((m) => m[1]);
  if (uids.length) {
    const read = http.get(`${BASE}/mail/inbox/${pick(uids.slice(0, 10))}`,
                          { tags: { name: 'read' } });
    check(read, { 'read: 200': (r) => r.status === 200 });
    think(2, 5);                                        // reading takes longer
  }

  const r = Math.random();
  if (r < 0.2) {
    check(http.get(`${BASE}/mail/inbox?q=report`, { tags: { name: 'search' } }),
          { 'search: 200': (res) => res.status === 200 });
  } else if (r < 0.5) {
    check(http.get(`${BASE}/mail/sent`, { tags: { name: 'sent' } }),
          { 'sent: 200': (res) => res.status === 200 });
  } else if (r < 0.7) {
    check(http.get(`${BASE}/contacts/`, { tags: { name: 'contacts' } }),
          { 'contacts: 200': (res) => res.status === 200 });
  } else if (r < 0.8) {
    const page = http.get(`${BASE}/compose`, { tags: { name: 'compose_page' } });
    think(3, 6);                                        // typing
    const to = `${pick(USERS)[0]}@webmail.local`;
    const sent = post('/compose', {
      csrf_token: csrf(page.body), to, subject: `k6 load test ${__VU}-${__ITER}`,
      body: 'Generated by the k6 load test (Step 8).',
    }, 'send', '/compose');
    check(sent, { 'send: 302 redirect': (res) => res.status === 302 });
  }
  think();

  if (Math.random() < 0.05) {                           // 5 %: log out, log in next time
    post('/logout', { csrf_token: csrf(inbox.body) }, 'logout', '/mail/inbox');
    loggedIn = false;
  }
  journeys.add(1);
}
