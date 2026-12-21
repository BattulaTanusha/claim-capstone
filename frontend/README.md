# ClaimSense web client

React 19 + TypeScript + Vite UI for the ClaimSense insurance claims queue. It displays generated open claims, streams triage progress over SSE, shows policy clause evidence and payout calculations, and submits handler approval, edit or rejection decisions.

Run `npm ci` and `npm run dev`. The Vite proxy forwards `/api/*` to the FastAPI service at `http://127.0.0.1:8000` by default. Override with `API_PROXY_TARGET`.
