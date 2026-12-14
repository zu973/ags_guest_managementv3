# -*- coding: utf-8 -*-
import os
import sqlite3
import secrets
from datetime import datetime
from urllib.parse import quote
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse, JSONResponse

# ==================== CONFIGURATION ====================
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "ags0960@1234")
DB_PATH = os.environ.get("DB_PATH", "ags_cloud_manager.db")
# =======================================================

app = FastAPI(title="AGS Cloud Proxy & Device Control")

def get_db():
    db_dir = os.path.dirname(os.path.abspath(DB_PATH))
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS proxy_pool (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proxy TEXT UNIQUE NOT NULL,
            api_id INTEGER DEFAULT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE NOT NULL,
            label TEXT NOT NULL,
            proxy_count INTEGER NOT NULL,
            status TEXT DEFAULT 'ACTIVE',
            created_at TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS api_usage_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            api_id INTEGER NOT NULL,
            device_id TEXT NOT NULL,
            device_model TEXT,
            ip_address TEXT,
            last_used TEXT NOT NULL,
            UNIQUE(api_id, device_id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS devices (
            device_id TEXT PRIMARY KEY,
            custom_name TEXT DEFAULT 'New User',
            device_model TEXT,
            os_info TEXT,
            ip_address TEXT,
            api_label TEXT DEFAULT 'None',
            status TEXT DEFAULT 'PENDING',
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()

init_db()

def normalize_proxy(raw_line: str) -> str | None:
    p = raw_line.strip()
    if not p or p.startswith("#"):
        return None
    if p.startswith(("http://", "https://", "socks5://", "socks4://")):
        return p
    parts = p.split(":")
    if len(parts) == 4:
        h, port, u, pw = [x.strip() for x in parts]
        return f"http://{quote(u, safe='')}:{quote(pw, safe='')}@{h}:{port}"
    if len(parts) == 2:
        return f"http://{parts[0].strip()}:{parts[1].strip()}"
    return None

def check_admin(request: Request):
    auth = request.headers.get("X-Admin-Pass", "")
    if auth != ADMIN_PASSWORD:
        raise HTTPException(status_code=401, detail="Unauthorized")

# ==================== PUBLIC API ENDPOINTS (FOR GENARETOR.PY) ====================

@app.get("/api/proxy/{token}", response_class=PlainTextResponse)
async def fetch_proxies_by_token(token: str, request: Request):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM api_keys WHERE token = ?", (token.strip(),))
    api_row = cur.fetchone()

    if not api_row or api_row["status"] != "ACTIVE":
        conn.close()
        raise HTTPException(status_code=403, detail="API_DISCONNECTED_OR_INVALID")

    dev_id = request.headers.get("X-Device-Id", "UNKNOWN_DEVICE").strip()
    dev_model = request.headers.get("X-Device-Model", "Unknown Model").strip()
    client_ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "0.0.0.0").split(",")[0].strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    cur.execute("""
        INSERT INTO api_usage_logs (api_id, device_id, device_model, ip_address, last_used)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(api_id, device_id) DO UPDATE SET
            device_model = excluded.device_model,
            ip_address = excluded.ip_address,
            last_used = excluded.last_used
    """, (api_row["id"], dev_id, dev_model, client_ip, now_str))

    cur.execute("UPDATE devices SET api_label = ?, last_seen = ? WHERE device_id = ?", (api_row["label"], now_str, dev_id))

    cur.execute("SELECT proxy FROM proxy_pool WHERE api_id = ?", (api_row["id"],))
    rows = cur.fetchall()
    conn.commit()
    conn.close()

    return "\n".join(r["proxy"] for r in rows)

@app.post("/api/device/heartbeat")
async def device_heartbeat(request: Request):
    data = await request.json()
    dev_id = str(data.get("device_id", "")).strip()
    dev_model = str(data.get("device_model", "Unknown")).strip()
    os_info = str(data.get("os_info", "Unknown")).strip()
    api_token = str(data.get("api_token", "")).strip()

    if not dev_id:
        raise HTTPException(status_code=400, detail="Missing device_id")

    client_ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "0.0.0.0").split(",")[0].strip()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db()
    cur = conn.cursor()

    api_label = ""
    if api_token:
        cur.execute("SELECT label FROM api_keys WHERE token = ?", (api_token,))
        ar = cur.fetchone()
        if ar:
            api_label = ar["label"]

    cur.execute("SELECT * FROM devices WHERE device_id = ?", (dev_id,))
    existing = cur.fetchone()

    if not existing:
        cur.execute("""
            INSERT INTO devices (device_id, custom_name, device_model, os_info, ip_address, api_label, status, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
        """, (dev_id, "Pending User", dev_model, os_info, client_ip, api_label or "None", now_str, now_str))
        status = "PENDING"
        name = "Pending User"
    else:
        new_api_lbl = api_label if api_label else existing["api_label"]
        cur.execute("""
            UPDATE devices SET device_model = ?, os_info = ?, ip_address = ?, api_label = ?, last_seen = ?
            WHERE device_id = ?
        """, (dev_model, os_info, client_ip, new_api_lbl, now_str, dev_id))
        status = existing["status"]
        name = existing["custom_name"]

    conn.commit()
    conn.close()
    return {"status": status, "name": name}

# ==================== ADMIN CONTROL ENDPOINTS ====================

@app.post("/admin/login")
async def admin_login(request: Request):
    data = await request.json()
    if str(data.get("password", "")).strip() == ADMIN_PASSWORD:
        return {"ok": True}
    raise HTTPException(status_code=401, detail="Wrong Password")

@app.get("/admin/state")
async def admin_state(request: Request):
    check_admin(request)
    base_url = str(request.base_url).rstrip("/")
    if "railway.app" in base_url and base_url.startswith("http://"):
        base_url = base_url.replace("http://", "https://", 1)

    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) as c FROM proxy_pool")
    total_proxies = cur.fetchone()["c"]

    cur.execute("SELECT COUNT(*) as c FROM proxy_pool WHERE api_id IS NULL")
    free_proxies = cur.fetchone()["c"]

    cur.execute("SELECT * FROM api_keys ORDER BY id DESC")
    apis = []
    for r in cur.fetchall():
        cur.execute("SELECT device_id, device_model, ip_address, last_used FROM api_usage_logs WHERE api_id = ?", (r["id"],))
        used_devs = [dict(u) for u in cur.fetchall()]
        apis.append({
            "id": r["id"],
            "token": r["token"],
            "url": f"{base_url}/api/proxy/{r['token']}",
            "label": r["label"],
            "proxy_count": r["proxy_count"],
            "status": r["status"],
            "created_at": r["created_at"],
            "device_count": len(used_devs),
            "devices": used_devs
        })

    cur.execute("SELECT * FROM devices ORDER BY last_seen DESC")
    all_devs = [dict(d) for d in cur.fetchall()]
    conn.close()

    return {
        "stats": {
            "total_proxies": total_proxies,
            "free_proxies": free_proxies,
            "assigned_proxies": total_proxies - free_proxies,
            "total_apis": len(apis),
            "pending_devices": len([d for d in all_devs if d["status"] == "PENDING"]),
            "approved_devices": len([d for d in all_devs if d["status"] == "APPROVED"]),
            "banned_devices": len([d for d in all_devs if d["status"] == "BANNED"]),
        },
        "apis": apis,
        "devices": all_devs
    }

@app.post("/admin/proxies/load")
async def load_proxies(request: Request):
    check_admin(request)
    data = await request.json()
    raw_text = data.get("proxies", "")
    lines = raw_text.splitlines()

    conn = get_db()
    cur = conn.cursor()
    added = 0
    for line in lines:
        norm = normalize_proxy(line)
        if norm:
            cur.execute("INSERT OR IGNORE INTO proxy_pool (proxy, api_id) VALUES (?, NULL)", (norm,))
            if cur.rowcount > 0:
                added += 1
    conn.commit()
    conn.close()
    return {"added": added}

@app.post("/admin/proxies/clear-free")
async def clear_free_proxies(request: Request):
    check_admin(request)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM proxy_pool WHERE api_id IS NULL")
    deleted = cur.rowcount
    conn.commit()
    conn.close()
    return {"deleted": deleted}

@app.post("/admin/api/create")
async def create_api(request: Request):
    check_admin(request)
    data = await request.json()
    label = str(data.get("label", "User API")).strip() or "User API"
    count = max(1, int(data.get("count", 300)))

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM proxy_pool WHERE api_id IS NULL LIMIT ?", (count,))
    free_rows = cur.fetchall()

    if len(free_rows) < count:
        conn.close()
        return JSONResponse(
            status_code=400,
            content={"error": f"পর্যাপ্ত ফ্রি প্রক্সি নেই! এখন মাত্র {len(free_rows)} টি ফ্রি প্রক্সি আছে। আগে Load Proxy থেকে আরও প্রক্সি পেস্ট করো।"}
        )

    token = secrets.token_urlsafe(24)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur.execute(
        "INSERT INTO api_keys (token, label, proxy_count, status, created_at) VALUES (?, ?, ?, 'ACTIVE', ?)",
        (token, label, count, now_str)
    )
    new_api_id = cur.lastrowid

    ids_to_assign = [(new_api_id, r["id"]) for r in free_rows]
    cur.executemany("UPDATE proxy_pool SET api_id = ? WHERE id = ?", ids_to_assign)
    conn.commit()
    conn.close()
    return {"ok": True, "token": token}

@app.post("/admin/api/toggle/{api_id}")
async def toggle_api(api_id: int, request: Request):
    check_admin(request)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT status FROM api_keys WHERE id = ?", (api_id,))
    row = cur.fetchone()
    if row:
        new_st = "DISCONNECTED" if row["status"] == "ACTIVE" else "ACTIVE"
        cur.execute("UPDATE api_keys SET status = ? WHERE id = ?", (new_st, api_id))
        conn.commit()
    conn.close()
    return {"ok": True}

@app.post("/admin/api/rename/{api_id}")
async def rename_api(api_id: int, request: Request):
    check_admin(request)
    data = await request.json()
    new_label = str(data.get("label", "")).strip()
    if new_label:
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE api_keys SET label = ? WHERE id = ?", (new_label, api_id))
        conn.commit()
        conn.close()
    return {"ok": True}

@app.delete("/admin/api/delete/{api_id}")
async def delete_api(api_id: int, request: Request):
    check_admin(request)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM proxy_pool WHERE api_id = ?", (api_id,))
    cur.execute("DELETE FROM api_usage_logs WHERE api_id = ?", (api_id,))
    cur.execute("DELETE FROM api_keys WHERE id = ?", (api_id,))
    conn.commit()
    conn.close()
    return {"ok": True}

@app.post("/admin/device/action")
async def device_action(request: Request):
    check_admin(request)
    data = await request.json()
    dev_id = str(data.get("device_id", "")).strip()
    action = str(data.get("action", "")).strip()
    name = str(data.get("name", "")).strip()

    conn = get_db()
    cur = conn.cursor()
    if action == "APPROVE":
        final_name = name if name else "Approved User"
        cur.execute("UPDATE devices SET status = 'APPROVED', custom_name = ? WHERE device_id = ?", (final_name, dev_id))
    elif action == "RENAME":
        if name:
            cur.execute("UPDATE devices SET custom_name = ? WHERE device_id = ?", (name, dev_id))
    elif action == "FUCK_OFF":
        cur.execute("UPDATE devices SET status = 'BANNED' WHERE device_id = ?", (dev_id,))
    elif action == "DELETE":
        cur.execute("DELETE FROM devices WHERE device_id = ?", (dev_id,))
    conn.commit()
    conn.close()
    return {"ok": True}

# ==================== BLACK & NAVY BLUE DASHBOARD UI ====================

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="bn">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AGS COMMAND CENTER — Proxy & Device Control</title>
<style>
  :root {
    --bg-black: #03060d;
    --bg-navy: #091226;
    --card-navy: #0d1a36;
    --card-border: #1b3263;
    --accent-blue: #2563eb;
    --accent-cyan: #38bdf8;
    --text-main: #f1f5f9;
    --text-dim: #94a3b8;
    --green: #10b981;
    --red: #ef4444;
    --red-dark: #991b1b;
    --yellow: #f59e0b;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', system-ui, sans-serif; }
  body {
    background: radial-gradient(circle at top right, #0f234d 0%, var(--bg-black) 55%);
    color: var(--text-main);
    min-height: 100vh;
  }
  .login-wrap {
    display: flex; align-items: center; justify-content: center; min-height: 100vh; padding: 20px;
  }
  .login-box {
    background: linear-gradient(145deg, var(--bg-navy), var(--bg-black));
    border: 1px solid var(--card-border);
    padding: 36px; border-radius: 16px; width: 100%; max-width: 400px;
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.8), 0 0 30px rgba(37, 99, 235, 0.15);
    text-align: center;
  }
  .login-box h1 { font-size: 24px; letter-spacing: 2px; color: var(--accent-cyan); margin-bottom: 8px; }
  .login-box p { color: var(--text-dim); font-size: 13px; margin-bottom: 24px; }
  input, textarea, select {
    width: 100%; background: #050b18; border: 1px solid var(--card-border);
    color: var(--text-main); padding: 12px 14px; border-radius: 10px; font-size: 14px;
    outline: none; transition: 0.2s;
  }
  input:focus, textarea:focus { border-color: var(--accent-cyan); box-shadow: 0 0 12px rgba(56, 189, 248, 0.2); }
  .btn {
    border: none; padding: 11px 18px; border-radius: 10px; font-weight: 600; cursor: pointer;
    font-size: 13px; transition: 0.2s; display: inline-flex; align-items: center; gap: 6px;
  }
  .btn-primary { background: linear-gradient(135deg, #1d4ed8, #0284c7); color: #fff; }
  .btn-primary:hover { filter: brightness(1.15); transform: translateY(-1px); }
  .btn-green { background: rgba(16, 185, 129, 0.18); color: #34d399; border: 1px solid #059669; }
  .btn-green:hover { background: #059669; color: #fff; }
  .btn-yellow { background: rgba(245, 158, 11, 0.18); color: #fbbf24; border: 1px solid #d97706; }
  .btn-yellow:hover { background: #d97706; color: #fff; }
  .btn-fuckoff {
    background: linear-gradient(135deg, #dc2626, #7f1d1d);
    color: #fff; border: 1px solid #f87171; font-weight: 800; letter-spacing: 0.5px;
    box-shadow: 0 0 15px rgba(220, 38, 38, 0.4);
  }
  .btn-fuckoff:hover { background: #ef4444; transform: scale(1.04); }
  .btn-ghost { background: #0a142b; color: var(--text-dim); border: 1px solid var(--card-border); }
  .btn-ghost:hover { color: #fff; border-color: var(--accent-cyan); }

  .topbar {
    background: rgba(9, 18, 38, 0.9); backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--card-border); padding: 16px 28px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
    position: sticky; top: 0; z-index: 50;
  }
  .brand { font-size: 20px; font-weight: 800; letter-spacing: 1.5px; color: var(--accent-cyan); }
  .brand span { color: #fff; }
  .container { max-width: 1320px; margin: 0 auto; padding: 24px 20px; }

  .stats-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 16px; margin-bottom: 24px;
  }
  .stat-card {
    background: linear-gradient(160deg, var(--card-navy), #060d1f);
    border: 1px solid var(--card-border); border-radius: 14px; padding: 18px;
  }
  .stat-card .lbl { font-size: 12px; color: var(--text-dim); text-transform: uppercase; letter-spacing: 1px; }
  .stat-card .val { font-size: 28px; font-weight: 800; margin-top: 6px; color: var(--accent-cyan); }

  .tabs { display: flex; gap: 10px; margin-bottom: 22px; flex-wrap: wrap; }
  .tab-btn {
    background: var(--bg-navy); border: 1px solid var(--card-border); color: var(--text-dim);
    padding: 12px 20px; border-radius: 12px; cursor: pointer; font-weight: 600; font-size: 14px;
    position: relative;
  }
  .tab-btn.active {
    background: linear-gradient(135deg, #1e3a8a, #0f172a);
    color: #fff; border-color: var(--accent-cyan);
    box-shadow: 0 0 20px rgba(56, 189, 248, 0.18);
  }
  .badge-count {
    background: var(--red); color: #fff; font-size: 11px; padding: 2px 7px; border-radius: 99px; margin-left: 6px;
  }

  .panel { display: none; }
  .panel.active { display: block; }
  .card {
    background: linear-gradient(180deg, var(--bg-navy), #050a17);
    border: 1px solid var(--card-border); border-radius: 16px; padding: 22px; margin-bottom: 20px;
  }
  .card h2 { font-size: 17px; color: var(--accent-cyan); margin-bottom: 14px; }

  .table-wrap { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 13px 12px; border-bottom: 1px solid rgba(27, 50, 99, 0.5); }
  th { color: var(--text-dim); font-weight: 600; text-transform: uppercase; font-size: 11px; letter-spacing: 0.8px; }
  tr:hover { background: rgba(37, 99, 235, 0.06); }

  .pill { padding: 4px 10px; border-radius: 99px; font-size: 11px; font-weight: 700; }
  .pill-active { background: rgba(16, 185, 129, 0.15); color: #34d399; border: 1px solid #059669; }
  .pill-off { background: rgba(245, 158, 11, 0.15); color: #fbbf24; border: 1px solid #d97706; }
  .pill-ban { background: rgba(239, 68, 68, 0.2); color: #f87171; border: 1px solid #dc2626; }

  .url-box {
    background: #030712; border: 1px solid #1e3a8a; padding: 7px 10px; border-radius: 8px;
    font-family: monospace; font-size: 12px; color: #7dd3fc; max-width: 310px;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: inline-block; vertical-align: middle;
  }
  .flex-row { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
  .dev-tag {
    background: #071126; border: 1px solid #1d4ed8; padding: 4px 8px; border-radius: 6px;
    font-size: 11px; margin: 2px 0; color: #cbd5e1;
  }
</style>
</head>
<body>

<div id="loginView" class="login-wrap">
  <div class="login-box">
    <h1>AGS <span>CLOUD</span></h1>
    <p>Navy & Black Command Center — Admin Access Only</p>
    <input type="password" id="passInput" placeholder="Enter Admin Password..." onkeydown="if(event.key==='Enter') doLogin()">
    <button id="unlockBtn" class="btn btn-primary" style="width:100%; justify-content:center; margin-top:14px;" onclick="doLogin()">UNLOCK DASHBOARD</button>
    <p id="loginErr" style="color:#f87171; margin-top:12px; margin-bottom:0;"></p>
  </div>
</div>

<div id="appView" style="display:none;">
  <div class="topbar">
    <div class="brand">AGS <span>COMMUNITY</span> // CLOUD CONTROL</div>
    <div class="flex-row">
      <button class="btn btn-ghost" onclick="refreshState()">↻ Refresh</button>
      <button class="btn btn-ghost" onclick="logout()">Logout</button>
    </div>
  </div>

  <div class="container">
    <div class="stats-grid">
      <div class="stat-card"><div class="lbl">Available Free Proxies</div><div class="val" id="stFree">0</div></div>
      <div class="stat-card"><div class="lbl">Assigned in APIs</div><div class="val" id="stAssigned">0</div></div>
      <div class="stat-card"><div class="lbl">Active Proxy APIs</div><div class="val" id="stApis">0</div></div>
      <div class="stat-card"><div class="lbl">Approved Devices</div><div class="val" style="color:#34d399;" id="stApproved">0</div></div>
      <div class="stat-card"><div class="lbl">Pending User Menu</div><div class="val" style="color:#fbbf24;" id="stPending">0</div></div>
    </div>

    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('tabDevices', this)">Approved Devices</button>
      <button class="tab-btn" onclick="switchTab('tabUserMenu', this)">User Menu (Confirm) <span class="badge-count" id="pendingBadge">0</span></button>
      <button class="tab-btn" onclick="switchTab('tabApi', this)">Proxy API Generator</button>
      <button class="tab-btn" onclick="switchTab('tabLoad', this)">Load Proxy</button>
      <button class="tab-btn" onclick="switchTab('tabBanned', this)">Banned / Wiped</button>
    </div>

    <!-- TAB 1: APPROVED DEVICES -->
    <div id="tabDevices" class="panel active">
      <div class="card">
        <h2>Approved Active Devices (Live Control)</h2>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>User / Device Name</th>
                <th>Device Model & OS</th>
                <th>Device ID</th>
                <th>Using API</th>
                <th>IP & Last Seen</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody id="approvedTable"></tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- TAB 2: USER MENU (PENDING CONFIRMATION) -->
    <div id="tabUserMenu" class="panel">
      <div class="card">
        <h2>User Menu — New Devices Waiting For Confirmation</h2>
        <p style="color:var(--text-dim); font-size:13px; margin-bottom:16px;">
          কেউ তোমার ফাইল রান করলে তার ডিভাইস এখানে আসবে। নাম লিখে <b>Confirm</b> করলে ড্যাশবোর্ডে যুক্ত হবে, আর অচেনা ডিভাইস হলে <b>FUCK OFF</b> চাপলে তার ফোন/পিসি থেকে ফোল্ডার ডিলিট হয়ে যাবে।
        </p>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Set User Name</th>
                <th>Device Model & OS</th>
                <th>Device ID</th>
                <th>IP Address</th>
                <th>Detected At</th>
                <th>Control</th>
              </tr>
            </thead>
            <tbody id="pendingTable"></tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- TAB 3: PROXY API GENERATOR -->
    <div id="tabApi" class="panel">
      <div class="card">
        <h2>Generate Unique Proxy API URL</h2>
        <div class="flex-row" style="margin-bottom:10px;">
          <input type="text" id="apiLabelInput" placeholder="কার জন্য API? নাম লেখো (যেমন: User 1 - Rahim)" style="max-width:340px;">
          <input type="number" id="apiCountInput" value="300" min="1" max="50000" placeholder="Proxy Count (300)" style="max-width:170px;">
          <button class="btn btn-primary" onclick="createApiUrl()">+ Generate Unique API URL</button>
        </div>
        <p style="color:var(--text-dim); font-size:12px;">প্রতিটি ইউজারের জন্য সম্পূর্ণ আলাদা ও ইউনিক URL তৈরি হবে এবং মেইন পুল থেকে নির্দিষ্ট সংখ্যক প্রক্সি কেটে ওই URL-এ হোস্ট হবে।</p>
      </div>

      <div class="card">
        <h2>Generated Proxy APIs & Device Usage Tracker</h2>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Owner Name</th>
                <th>Unique Proxy API URL</th>
                <th>Proxies</th>
                <th>Devices Ran This API</th>
                <th>Status</th>
                <th>Controls</th>
              </tr>
            </thead>
            <tbody id="apiTable"></tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- TAB 4: LOAD PROXY -->
    <div id="tabLoad" class="panel">
      <div class="card">
        <h2>Load Raw Proxies (Paste Box)</h2>
        <p style="color:var(--text-dim); font-size:13px; margin-bottom:12px;">
          এখানে সরাসরি প্রক্সি পেস্ট করো (<code>ip:port</code>, <code>ip:port:user:pass</code>, বা <code>socks5://...</code>)। ডুপ্লিকেট অটো বাদ যাবে।
        </p>
        <textarea id="proxyPasteArea" rows="10" placeholder="socks5://208.102.51.6:58208&#10;192.168.1.1:8080:user:pass&#10;..."></textarea>
        <div class="flex-row" style="margin-top:14px;">
          <button class="btn btn-primary" onclick="loadProxies()">Load Proxies Into Pool</button>
          <button class="btn btn-ghost" onclick="clearFreeProxies()">Clear Unused Pool</button>
          <span id="loadMsg" style="color:#34d399; font-size:13px;"></span>
        </div>
      </div>
    </div>

    <!-- TAB 5: BANNED DEVICES -->
    <div id="tabBanned" class="panel">
      <div class="card">
        <h2>Banned Devices (Folder Wipe Triggered)</h2>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Device Model</th>
                <th>Device ID</th>
                <th>IP</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody id="bannedTable"></tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
let adminPass = localStorage.getItem("ags_admin_pass") || "";

async function apiReq(url, method="GET", body=null) {
  const opts = { method, headers: { "X-Admin-Pass": adminPass, "Content-Type": "application/json" } };
  if (body) opts.body = JSON.stringify(body);
  const res = await fetch(url, opts);
  if (res.status === 401) { logout(); throw new Error("Unauthorized"); }
  return res;
}

async function doLogin() {
  const p = document.getElementById("passInput").value.trim();
  const errEl = document.getElementById("loginErr");
  const btn = document.getElementById("unlockBtn");
  errEl.innerText = "";
  if (!p) {
    errEl.innerText = "পাসওয়ার্ড লেখো!";
    return;
  }
  btn.innerText = "CHECKING...";
  try {
    const res = await fetch("/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: p })
    });
    if (res.ok) {
      adminPass = p;
      localStorage.setItem("ags_admin_pass", p);
      document.getElementById("loginView").style.display = "none";
      document.getElementById("appView").style.display = "block";
      refreshState();
    } else {
      errEl.innerText = "ভুল পাসওয়ার্ড!";
    }
  } catch (e) {
    errEl.innerText = "সার্ভার কানেকশন এরর!";
  } finally {
    btn.innerText = "UNLOCK DASHBOARD";
  }
}

function logout() {
  localStorage.removeItem("ags_admin_pass");
  adminPass = "";
  document.getElementById("appView").style.display = "none";
  document.getElementById("loginView").style.display = "flex";
}

function switchTab(id, btn) {
  document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
  document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
  document.getElementById(id).classList.add("active");
  btn.classList.add("active");
}

async function refreshState() {
  const res = await apiReq("/admin/state");
  const data = await res.json();

  document.getElementById("stFree").innerText = data.stats.free_proxies;
  document.getElementById("stAssigned").innerText = data.stats.assigned_proxies;
  document.getElementById("stApis").innerText = data.stats.total_apis;
  document.getElementById("stApproved").innerText = data.stats.approved_devices;
  document.getElementById("stPending").innerText = data.stats.pending_devices;
  document.getElementById("pendingBadge").innerText = data.stats.pending_devices;

  const appTb = document.getElementById("approvedTable");
  appTb.innerHTML = "";
  data.devices.filter(d => d.status === "APPROVED").forEach(d => {
    appTb.innerHTML += `<tr>
      <td><b style="color:#38bdf8;">${esc(d.custom_name)}</b></td>
      <td>${esc(d.device_model)}<br><small style="color:var(--text-dim)">${esc(d.os_info)}</small></td>
      <td><code>${esc(d.device_id)}</code></td>
      <td><span class="pill pill-active">${esc(d.api_label)}</span></td>
      <td>${esc(d.ip_address)}<br><small style="color:var(--text-dim)">${esc(d.last_seen)}</small></td>
      <td class="flex-row">
        <button class="btn btn-ghost" onclick="renameDevice('${esc(d.device_id)}', '${esc(d.custom_name)}')">Edit Name</button>
        <button class="btn btn-fuckoff" onclick="fuckOffDevice('${esc(d.device_id)}', '${esc(d.custom_name)}')">FUCK OFF</button>
      </td>
    </tr>`;
  });

  const penTb = document.getElementById("pendingTable");
  penTb.innerHTML = "";
  data.devices.filter(d => d.status === "PENDING").forEach(d => {
    const safeId = d.device_id.replace(/[^a-zA-Z0-9]/g, "_");
    penTb.innerHTML += `<tr>
      <td><input type="text" id="name_${safeId}" placeholder="ইউজারের নাম লেখো..." style="max-width:190px;"></td>
      <td><b>${esc(d.device_model)}</b><br><small style="color:var(--text-dim)">${esc(d.os_info)}</small></td>
      <td><code>${esc(d.device_id)}</code></td>
      <td>${esc(d.ip_address)}</td>
      <td>${esc(d.first_seen)}</td>
      <td class="flex-row">
        <button class="btn btn-green" onclick="approveDevice('${esc(d.device_id)}', 'name_${safeId}')">✔ Confirm</button>
        <button class="btn btn-fuckoff" onclick="fuckOffDevice('${esc(d.device_id)}', 'Pending Device')">FUCK OFF</button>
      </td>
    </tr>`;
  });

  const banTb = document.getElementById("bannedTable");
  banTb.innerHTML = "";
  data.devices.filter(d => d.status === "BANNED").forEach(d => {
    banTb.innerHTML += `<tr>
      <td>${esc(d.custom_name)}</td>
      <td>${esc(d.device_model)}</td>
      <td><code>${esc(d.device_id)}</code></td>
      <td>${esc(d.ip_address)}</td>
      <td><button class="btn btn-ghost" onclick="deleteDevice('${esc(d.device_id)}')">Remove Record</button></td>
    </tr>`;
  });

  const apiTb = document.getElementById("apiTable");
  apiTb.innerHTML = "";
  data.apis.forEach(a => {
    const devListHtml = a.devices.length === 0
      ? `<span style="color:var(--text-dim)">0 devices</span>`
      : `<b>${a.device_count} Device(s):</b>` + a.devices.map(u => `<div class="dev-tag">${esc(u.device_model)} (${esc(u.device_id.slice(0,10))}...)</div>`).join("");

    const stPill = a.status === "ACTIVE"
      ? `<span class="pill pill-active">ACTIVE</span>`
      : `<span class="pill pill-off">DISCONNECTED</span>`;

    apiTb.innerHTML += `<tr>
      <td><b>${esc(a.label)}</b></td>
      <td>
        <span class="url-box" title="${esc(a.url)}">${esc(a.url)}</span>
        <button class="btn btn-ghost" style="padding:6px 10px;" onclick="copyUrl('${esc(a.url)}')">Copy</button>
      </td>
      <td><b>${a.proxy_count}</b></td>
      <td>${devListHtml}</td>
      <td>${stPill}</td>
      <td class="flex-row">
        <button class="btn btn-ghost" onclick="renameApi(${a.id}, '${esc(a.label)}')">Name</button>
        <button class="btn btn-yellow" onclick="toggleApi(${a.id})">${a.status === "ACTIVE" ? "Disconnect" : "Connect"}</button>
        <button class="btn btn-fuckoff" style="padding:8px 12px;" onclick="deleteApi(${a.id})">Delete</button>
      </td>
    </tr>`;
  });
}

async function loadProxies() {
  const txt = document.getElementById("proxyPasteArea").value;
  if (!txt.trim()) return;
  const res = await apiReq("/admin/proxies/load", "POST", { proxies: txt });
  const d = await res.json();
  document.getElementById("proxyPasteArea").value = "";
  document.getElementById("loadMsg").innerText = `✔ নতুন ${d.added} টি প্রক্সি লোড হয়েছে!`;
  refreshState();
}

async function clearFreeProxies() {
  if (!confirm("সব অব্যবহৃত (Free) প্রক্সি মুছে ফেলবে?")) return;
  await apiReq("/admin/proxies/clear-free", "POST");
  refreshState();
}

async function createApiUrl() {
  const label = document.getElementById("apiLabelInput").value.trim() || "User API";
  const count = parseInt(document.getElementById("apiCountInput").value) || 300;
  const res = await apiReq("/admin/api/create", "POST", { label, count });
  const d = await res.json();
  if (!res.ok) { alert(d.error || "Error creating API"); return; }
  document.getElementById("apiLabelInput").value = "";
  refreshState();
}

async function toggleApi(id) { await apiReq(`/admin/api/toggle/${id}`, "POST"); refreshState(); }
async function renameApi(id, oldName) {
  const n = prompt("নতুন নাম লেখো:", oldName);
  if (n && n.trim()) { await apiReq(`/admin/api/rename/${id}`, "POST", { label: n.trim() }); refreshState(); }
}
async function deleteApi(id) {
  if (!confirm("এই API URL এবং এর প্রক্সিগুলো ডিলিট করবে?")) return;
  await apiReq(`/admin/api/delete/${id}`, "DELETE");
  refreshState();
}

async function approveDevice(devId, inputId) {
  const nameVal = document.getElementById(inputId).value.trim() || "Approved User";
  await apiReq("/admin/device/action", "POST", { device_id: devId, action: "APPROVE", name: nameVal });
  refreshState();
}
async function renameDevice(devId, oldName) {
  const n = prompt("ইউজারের নাম সেট করো:", oldName);
  if (n && n.trim()) { await apiReq("/admin/device/action", "POST", { device_id: devId, action: "RENAME", name: n.trim() }); refreshState(); }
}
async function fuckOffDevice(devId, name) {
  if (!confirm(`WARNING: "${name}" (${devId}) এর ডিভাইস থেকে পুরো ফোল্ডার রিমুভ করে ব্যান করবে?`)) return;
  await apiReq("/admin/device/action", "POST", { device_id: devId, action: "FUCK_OFF" });
  refreshState();
}
async function deleteDevice(devId) {
  await apiReq("/admin/device/action", "POST", { device_id: devId, action: "DELETE" });
  refreshState();
}
function copyUrl(u) { navigator.clipboard.writeText(u); alert("API URL Copied:\n" + u); }
function esc(s) { return String(s || "").replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m])); }

if (adminPass) {
  apiReq("/admin/state").then(r => {
    if (r.ok) {
      document.getElementById("loginView").style.display = "none";
      document.getElementById("appView").style.display = "block";
      refreshState();
    }
  }).catch(() => {});
}
setInterval(() => { if (adminPass && document.getElementById("appView").style.display === "block") refreshState(); }, 8000);
</script>
</body>
</html>
"""

@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    return DASHBOARD_HTML
