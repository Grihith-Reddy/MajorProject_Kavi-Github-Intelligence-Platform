import http from 'k6/http';
import { check, sleep } from 'k6';

// Reads run at volume. Chat runs at a rate one signed-in user is allowed: the API limits each
// caller to RATE_LIMIT_EXPENSIVE_PER_MINUTE (12 by default) AI calls a minute, so one chat
// every 6 seconds stays inside it. To load-test chat harder, pass several users' tokens.
export const options = {
  scenarios: {
    reads: { executor: 'constant-vus', vus: 50, duration: '15m', exec: 'reads' },
    chat: { executor: 'constant-vus', vus: 1, duration: '15m', exec: 'chat' },
  },
  thresholds: {
    http_req_failed: ['rate<0.005'],
    'http_req_duration{scenario:reads}': ['p(95)<2000'],
    'http_req_duration{scenario:chat}': ['p(95)<30000'],
  },
};

const baseUrl = __ENV.BASE_URL || 'http://localhost:8000';
const bearerToken = __ENV.BEARER_TOKEN || '';
const repoId = __ENV.REPO_ID || '';

function headers() {
  return {
    Authorization: `Bearer ${bearerToken}`,
    'Content-Type': 'application/json',
  };
}

export function reads() {
  const knowledge = http.get(`${baseUrl}/api/knowledge/repositories/${repoId}/entries`, { headers: headers() });
  check(knowledge, { 'knowledge status is 200': (res) => res.status === 200 });
  sleep(1);
}

export function chat() {
  // The app's chat endpoint streams Server-Sent Events; k6 reads the whole stream.
  const answer = http.post(
    `${baseUrl}/api/chat/stream`,
    JSON.stringify({ repo_id: repoId, query: 'Summarize the most recent architecture changes.' }),
    { headers: headers(), timeout: '60s' }
  );
  check(answer, {
    'chat status is 200': (res) => res.status === 200,
    'chat finished': (res) => String(res.body).includes('event: done'),
  });
  sleep(6);
}
