# KAVI Workflows

## 1) User Authentication
1. User clicks "Login" and authenticates via Firebase.
2. Firebase returns an ID token to the frontend.
3. Frontend includes the token on all API calls.
4. Backend validates the token using Firebase Admin SDK and upserts the user.

## 2) GitHub Connection
1. After Firebase login, frontend checks `/github/status`.
2. If not connected, user is redirected to GitHub Connect page.
3. Frontend requests `/github/connect-url` and redirects the user.
4. GitHub redirects back to `/github/callback` with `code` and `state`.
5. Backend exchanges code for an access token and stores it encrypted.

## 3) Repository Sync
1. User chooses a repository to sync.
2. Frontend posts to `/ingestion/repositories/sync`, which queues a sync job and returns its id.
3. The job fetches only PRs changed since the last sync: commits, comments and reviews.
4. An AI summary is generated once per PR and stored in `knowledge_entries`, with an embedding for semantic search.
5. File mappings are created for approximate line ranges; the frontend polls `/ingestion/jobs/{id}` for progress.

## 4) Chat Query
1. User asks a question on the Chat page.
2. Frontend posts to `/chat/stream` (Server-Sent Events).
3. A Gemini agent searches KAVI's memory with hybrid retrieval (keyword, full-text and semantic, fused with RRF) and can read PRs and files through its tools.
4. The answer streams back with its reasoning steps and citations to the pull requests and files it used.

## 5) File Detail
1. User selects a file from the dashboard.
2. Frontend calls `/knowledge/files` with repo and path.
3. Backend returns related PRs, summaries, and line ranges.
