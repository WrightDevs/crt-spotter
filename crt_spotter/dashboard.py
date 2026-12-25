"""Admin metrics dashboard (stdlib only).

Runs as a thread inside the worker process so it reads the same
SQLite database on the persistent disk. Protected by DASHBOARD_TOKEN
env var; if unset, the dashboard does not start.

Endpoints:
  GET /              HTML dashboard (token via ?token= or cookie)
  GET /api/metrics   JSON metrics (Authorization: Bearer <token>)
  GET /healthz       unauthenticated liveness
"""
from __future__ import annotations

import hmac
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


def collect_metrics(db_path: str) -> dict:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc)
    def q(sql, args=()):
        try:
            return conn.execute(sql, args).fetchall()
        except sqlite3.Error:
            return []
    def one(sql, args=(), default=0):
        rows = q(sql, args)
        return rows[0][0] if rows and rows[0][0] is not None else default

    def since(days):
        return (now - timedelta(days=days)).isoformat()

    users = {
        "total": one("SELECT COUNT(*) FROM users"),
        "active": one("SELECT COUNT(*) FROM users WHERE status='active'"),
        "stopped": one("SELECT COUNT(*) FROM users WHERE status='stopped'"),
        "blocked": one("SELECT COUNT(*) FROM users WHERE status='blocked'"),
        "new_24h": one("SELECT COUNT(*) FROM users WHERE created_at>=?",
                       (since(1),)),
        "new_7d": one("SELECT COUNT(*) FROM users WHERE created_at>=?",
                      (since(7),)),
        "new_30d": one("SELECT COUNT(*) FROM users WHERE created_at>=?",
                       (since(30),)),
        "by_plan": {r[0]: r[1] for r in q(
            "SELECT plan, COUNT(*) FROM users GROUP BY plan")},
        "growth_30d": [
            {"date": r[0], "signups": r[1]} for r in q(
                "SELECT substr(created_at,1,10), COUNT(*) FROM users "
                "WHERE created_at>=? GROUP BY 1 ORDER BY 1", (since(30),))],
        "recent": [dict(r) for r in q(
            "SELECT username, first_name, plan, status, created_at "
            "FROM users ORDER BY created_at DESC LIMIT 10")],
    }
    prev7 = one("SELECT COUNT(*) FROM users WHERE created_at>=? "
                "AND created_at<?", (since(14), since(7)))
    users["growth_rate_7d_pct"] = (
        round(100 * (users["new_7d"] - prev7) / prev7, 1) if prev7 else None)

    setups = {
        "total": one("SELECT COUNT(*) FROM setups"),
        "live": one("SELECT COUNT(*) FROM setups WHERE status='live' "
                    "AND (c3_close_time IS NULL OR c3_close_time>?)",
                    (now.isoformat(),)),
        "invalidated": one(
            "SELECT COUNT(*) FROM setups WHERE status='invalidated'"),
        "last_7d": one("SELECT COUNT(*) FROM setups WHERE created_at>=?",
                       (since(7),)),
        "by_symbol": {r[0]: r[1] for r in q(
            "SELECT symbol, COUNT(*) FROM setups GROUP BY symbol "
            "ORDER BY 2 DESC")},
        "by_timeframe": {r[0]: r[1] for r in q(
            "SELECT timeframe, COUNT(*) FROM setups GROUP BY timeframe")},
        "by_direction": {r[0]: r[1] for r in q(
            "SELECT direction, COUNT(*) FROM setups GROUP BY direction")},
        "per_day_30d": [
            {"date": r[0], "setups": r[1]} for r in q(
                "SELECT substr(created_at,1,10), COUNT(*) FROM setups "
                "WHERE created_at>=? GROUP BY 1 ORDER BY 1", (since(30),))],
    }
    alerts = {
        "sent": one("SELECT COUNT(*) FROM alerts_outbox "
                    "WHERE status='sent'"),
        "pending": one("SELECT COUNT(*) FROM alerts_outbox "
                       "WHERE status='pending'"),
        "sent_24h": one("SELECT COUNT(*) FROM alerts_outbox "
                        "WHERE sent_at>=?", (since(1),)),
        "sent_7d": one("SELECT COUNT(*) FROM alerts_outbox "
                       "WHERE sent_at>=?", (since(7),)),
        "by_kind": {r[0]: r[1] for r in q(
            "SELECT kind, COUNT(*) FROM alerts_outbox GROUP BY kind")},
    }
    pairs = {r[0]: r[1] for r in q(
        "SELECT pair, COUNT(*) FROM user_pairs WHERE enabled=1 "
        "GROUP BY pair ORDER BY 2 DESC")}
    platform = {
        "api_credits_today": one(
            "SELECT credits_used FROM api_credits WHERE utc_date=?",
            (now.strftime("%Y-%m-%d"),)),
        "api_credits_7d": [
            {"date": r[0], "credits": r[1]} for r in q(
                "SELECT utc_date, credits_used FROM api_credits "
                "ORDER BY utc_date DESC LIMIT 7")],
        "providers": [dict(r) for r in q(
            "SELECT provider, state, failure_count, last_failure_reason, "
            "last_failure_at FROM provider_circuits")],
        "subscriptions": one("SELECT COUNT(*) FROM subscriptions "
                             "WHERE status='active'"),
        "db_size_mb": round(os.path.getsize(db_path) / 1e6, 2)
        if os.path.exists(db_path) else None,
    }
    conn.close()
    return {"generated_at": now.isoformat(), "users": users,
            "setups": setups, "alerts": alerts,
            "pair_popularity": pairs, "platform": platform}


PAGE = """<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>CRT Spotter — Metrics</title>
<style>
body{font-family:Inter,system-ui,sans-serif;background:#fff;color:#0a0a0a;
margin:0;padding:32px;max-width:1100px;margin:auto}
h1{font-size:24px;letter-spacing:-.02em} h2{font-size:15px;margin:32px 0 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}
.card{background:#f5f5f5;border-radius:14px;padding:18px}
.card b{font-size:30px;display:block;letter-spacing:-.03em}
.card span{color:#666;font-size:13px}
table{border-collapse:collapse;width:100%;font-size:14px}
td,th{text-align:left;padding:7px 10px;border-bottom:1px solid #eee}
.bar{height:8px;background:#0a0a0a;border-radius:4px}
.mut{color:#888;font-size:13px}
</style></head><body>
<h1>CRT Spotter — Metrics</h1><p class=mut id=ts></p>
<div class=grid id=cards></div>
<h2>User growth — signups, last 30 days</h2><div id=growth></div>
<h2>Setups by instrument</h2><div id=symbols></div>
<h2>Recent signups</h2><div id=recent></div>
<h2>Platform</h2><div id=platform></div>
<script>
const t=new URLSearchParams(location.search).get('token')||'';
fetch('/api/metrics',{headers:{Authorization:'Bearer '+t}})
.then(r=>r.json()).then(m=>{
 document.getElementById('ts').textContent='Updated '+m.generated_at;
 const u=m.users,s=m.setups,a=m.alerts;
 const cards=[[u.total,'Total users'],[u.active,'Active'],
  [u.new_7d,'New · 7 days'],[u.new_30d,'New · 30 days'],
  [s.live,'Live CRTs'],[s.total,'Setups spotted'],
  [a.sent,'Alerts sent'],[a.sent_24h,'Alerts · 24h'],
  [m.platform.api_credits_today,'API credits today'],
  [u.blocked+u.stopped,'Stopped / blocked']];
 document.getElementById('cards').innerHTML=cards.map(
  c=>`<div class=card><b>${c[0]}</b><span>${c[1]}</span></div>`).join('');
 const bars=(rows,k,v)=>{const max=Math.max(1,...rows.map(r=>r[v]));
  return '<table>'+rows.map(r=>`<tr><td>${r[k]}</td><td style="width:60%">
  <div class=bar style="width:${100*r[v]/max}%"></div></td>
  <td>${r[v]}</td></tr>`).join('')+'</table>'};
 document.getElementById('growth').innerHTML=
  bars(m.users.growth_30d,'date','signups')||'<p class=mut>No signups yet.</p>';
 document.getElementById('symbols').innerHTML=bars(
  Object.entries(s.by_symbol).map(([k,v])=>({k,v})),'k','v');
 document.getElementById('recent').innerHTML='<table><tr><th>User</th>'+
  '<th>Plan</th><th>Status</th><th>Joined</th></tr>'+u.recent.map(r=>
  `<tr><td>${r.username?'@'+r.username:(r.first_name||'—')}</td>
   <td>${r.plan}</td><td>${r.status}</td><td>${r.created_at.slice(0,10)}</td></tr>`
  ).join('')+'</table>';
 document.getElementById('platform').innerHTML='<table>'+
  m.platform.providers.map(p=>`<tr><td>${p.provider}</td><td>${p.state}</td>
  <td>${p.failure_count} failures</td></tr>`).join('')+
  `<tr><td>Database</td><td colspan=2>${m.platform.db_size_mb} MB</td></tr>
   <tr><td>Active subscriptions</td><td colspan=2>${m.platform.subscriptions}</td></tr></table>`;
});
</script></body></html>"""


def make_handler(db_path: str, token: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _authed(self, query: dict) -> bool:
            supplied = ""
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                supplied = auth[7:]
            elif query.get("token"):
                supplied = query["token"][0]
            return bool(supplied) and hmac.compare_digest(supplied, token)

        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path == "/healthz":
                return self._send(200, "ok", "text/plain")
            if not self._authed(query):
                return self._send(401, "Unauthorized. Add ?token=…",
                                  "text/plain")
            if parsed.path == "/api/metrics":
                return self._send(200, json.dumps(
                    collect_metrics(db_path)), "application/json")
            if parsed.path == "/":
                return self._send(200, PAGE, "text/html; charset=utf-8")
            return self._send(404, "Not found", "text/plain")

        def _send(self, code, body, ctype):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Handler


def start_dashboard(db_path: str) -> threading.Thread | None:
    """Start dashboard thread if DASHBOARD_TOKEN is set."""
    token = os.environ.get("DASHBOARD_TOKEN", "")
    if not token:
        print("Dashboard disabled (DASHBOARD_TOKEN not set)", flush=True)
        return None
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port),
                                 make_handler(db_path, token))
    t = threading.Thread(target=server.serve_forever,
                         name="dashboard", daemon=True)
    t.start()
    print(f"Dashboard listening on port {port}", flush=True)
    return t
