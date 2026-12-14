# AGS Cloud Manager — Proxy API & Device Control Panel

A FastAPI-powered **Black & Navy Blue** web dashboard for managing proxy pools, generating unique per-user proxy API URLs, and monitoring or controlling connected client devices.

---

## Features

- **Dark Navy & Black Command UI:** Clean single-page admin dashboard with real-time stats and auto-refresh.
- **Bulk Proxy Pool Loader:** Paste raw proxies (`ip:port`, `ip:port:user:pass`, `socks5://...`) with automatic formatting and deduplication.
- **Unique Per-User Proxy APIs:** Carve out a custom number of proxies (e.g., 300 per user) into isolated, unique API URLs (`/api/proxy/<token>`).
- **Live Usage & Telemetry:** Track how many devices are using each API URL, rename owners, or instantly disconnect/delete any API key.
- **Device Authorization Control:** Review incoming devices in the **User Menu**, assign custom user names, approve access, or revoke unauthorized devices.
- **Auto Docker Deployment:** Pre-configured with `Dockerfile` and `railway.json` for zero-config deployment on Railway.

---

## Project Structure

```text
AGS-CLOUD-MANAGER/
├── server.py          # FastAPI backend, API endpoints & web dashboard
├── requirements.txt   # Python dependencies
├── Dockerfile         # Container build configuration
├── railway.json       # Railway auto-deploy & restart settings
└── README.md          # Project documentation
