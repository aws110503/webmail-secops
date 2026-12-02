// ---------------------------------------------------------------------------
// k6 load test: realistic webmail users (Step 8).
//
// Each virtual user (VU) logs in once as alice, bob or carol, then loops over a
// user journey with think time: inbox -> read a mail -> (search | sent | contacts
// | compose+send) and occasionally logs out and back in.
//
//   PROFILE=smoke|gate|load|stress|breakpoint   (default smoke)  - see PROFILES below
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
  // pipeline load gate: 10 users for ~1 minute, after every deployment (CD)
  gate: {
    executor: 'ramping-vus', startVUs: 0, gracefulRampDown: '10s',
    stages: [{ duration: '15s', target: 10 }, { duration: '45s', target: 10 }],
  },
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
  // breakpoint: +20 users per minute up to 400, stopped automatically when the
  // platform breaks (see BREAK thresholds below). Answers "what is the capacity?"
  breakpoint: {
    executor: 'ramping-vus', startVUs: 0, gracefulRampDown: '30s',
    stages: [{ duration: '20m', target: 400 }],
  },
};
if (!PROFILES[PROFILE]) throw new Error(`unknown PROFILE ${PROFILE}`);

// SLOs: every profile must meet them...
const SLO = {
  http_req_failed: ['rate<0.01'],                     // < 1 % errors
  http_req_duration: ['p(95)<500'],                   // all pages: p95 < 500 ms
  'http_req_duration{name:inbox}': ['p(95)<800'],     // mailbox listing: p95 < 800 ms
  'http_req_duration{name:read}': ['p(95)<500'],
  'http_req_duration{name:sent}': ['p(95)<800'],
  'http_req_duration{name:search}': ['p(95)<800'],
  'http_req_duration{name:send}': ['p(95)<1000'],
  checks: ['rate>0.99'],
  webmail_session_lost: ['count==0'],
};
// ...except the breakpoint test, which is EXPECTED to exceed them: it only stops
// (abortOnFail) once the platform is clearly broken: > 5 % errors or p95 > 2 s.
const BREAK = {
  http_req_failed: [{ threshold: 'rate<0.05', abortOnFail: true, delayAbortEval: '1m' }],
  http_req_duration: [{ threshold: 'p(95)<2000', abortOnFail: true, delayAbortEval: '1m' }],
  'http_req_duration{name:inbox}': ['p(95)<800'],     // shown in the summary, not aborting
  checks: ['rate>0.95'],
};

export const options = {
  scenarios: { users: PROFILES[PROFILE] },
  insecureSkipTLSVerify: true,           // self-signed test certificate
  // k6 empties each VU's cookie jar at the start of every iteration by default:
  // the session cookie would only live for the iteration that logged in.
  noCookiesReset: true,
  // Never follow redirects silently: a lost session must show up as a 302,
  // not as a fast 200 on the login page (that bug hid 83 % of the real load).
  maxRedirects: 0,
  // No "url" tag: /mail/inbox/<uid> would create one time series per message.
  // Pages are grouped by the "name" tag set on every request below.
  systemTags: ['status', 'method', 'name', 'scenario', 'expected_response', 'check'],
  // Service-level objectives: k6 exits with code 99 if one is missed.
  thresholds: PROFILE === 'breakpoint' ? BREAK : SLO,
  summaryTrendStats: ['avg', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

const journeys = new Counter('webmail_journeys');       // completed user journeys
const sessionLost = new Counter('webmail_session_lost'); // must stay at 0
let loggedIn = false;                                   // module scope = per VU

const think = (min = 1, max = 3) => sleep(min + Math.random() * (max - min));
const csrf = (body) => ((body || '').match(/name="csrf_token" value="([^"]+)"/) || [])[1];
const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
// A real page of the mailbox: 200, and the folder or message markup is present
// (not the login form, whose URL may contain next=/mail/...).
const isPage = (r, marker) => r.status === 200 && !r.body.includes('name="password"')
  && (marker === undefined || r.body.includes(marker));
const FOLDER = /<table class="messages">|class="empty">No messages/;
const isFolder = (r) => isPage(r) && FOLDER.test(r.body);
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
  if (inbox.status === 302) {                           // session lost: count it, log in again
    sessionLost.add(1);
    loggedIn = false;
    return;
  }
  if (!check(inbox, { 'inbox: folder page': isFolder })) { loggedIn = false; return; }
  think();

  const uids = [...inbox.body.matchAll(/href="\/mail\/inbox\/(\d+)"/g)].map((m) => m[1]);
  if (uids.length) {
    const read = http.get(`${BASE}/mail/inbox/${pick(uids.slice(0, 10))}`,
                          { tags: { name: 'read' } });
    check(read, { 'read: message page': (r) => isPage(r, 'csrf_token') });
    think(2, 5);                                        // reading takes longer
  }

  const r = Math.random();
  if (r < 0.2) {
    check(http.get(`${BASE}/mail/inbox?q=report`, { tags: { name: 'search' } }),
          { 'search: folder page': isFolder });
  } else if (r < 0.5) {
    check(http.get(`${BASE}/mail/sent`, { tags: { name: 'sent' } }),
          { 'sent: folder page': isFolder });
  } else if (r < 0.7) {
    check(http.get(`${BASE}/contacts/`, { tags: { name: 'contacts' } }),
          { 'contacts: page': (res) => isPage(res, 'contacts') });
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
