"""Biggest Seller VPN - backend API for the Android app and Telegram bot.

Endpoints:
  POST /api/login            {code} -> customer configs + expiry (used by the app)
  POST /api/admin/create     {admin_secret, name, telegram_id, days} -> {code, configs}
  POST /api/admin/register   {admin_secret, code, configs, expires_at, ...}
                             -> register a customer provisioned elsewhere
                             (subscription bot) so the app can log in with it
  POST /api/admin/renew      {admin_secret, code, days} -> {expires_at}
  POST /api/admin/revoke     {admin_secret, code} -> marks the record inactive
                             (kernel-peer removal is the subscription bot's
                             job, via the node agent API — see admin_revoke)
  GET  /api/admin/list       ?admin_secret=... -> customer list
  GET  /health               -> ok

This service does NOT provision WireGuard peers itself. The subscription
bot provisions peers on the GCP v2 node(s) via the node agent API and
registers each code here with /api/admin/register, so /api/login can
serve the configs to the app. Direct provisioning over SSH (the old
Vultr fleet) was removed in the Dec 2026 rewire; /api/admin/create and
the admin create-code form now return a disabled error.
"""
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone

from flask import Flask, jsonify, request

DATA_DIR = os.environ.get("DATA_DIR", "/data")
CUSTOMERS_FILE = os.path.join(DATA_DIR, "vpn_customers.json")
ANNOUNCEMENTS_FILE = os.path.join(DATA_DIR, "announcements.json")
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "")

# VPN nodes (generic list — same node schema as the subscription bot:
# id, host, country, subnet, server_ip). Four countries: Singapore is
# live; Japan / UK / USA have host=None until their GCP VMs are built
# and are skipped by /api/login, so the app never shows a dead toggle
# for a pending country. /api/login returns the `servers` map from
# these keys, and the app builds one toggle per key and looks up
# configs[key] — so the keys here must always match the keys in a
# customer's stored configs.
SERVERS = {
    "singapore": {"id": "singapore", "host": "34.143.232.211", "country": "Singapore", "subnet": "10.66.66", "server_ip": "10.66.66.1"},
    "japan": {"id": "japan", "host": "34.146.164.146", "country": "Japan", "subnet": "10.67.66", "server_ip": "10.67.66.1"},
    "uk": {"id": "uk", "host": "34.39.96.141", "country": "UK", "subnet": "10.68.66", "server_ip": "10.68.66.1"},
    "usa": {"id": "usa", "host": "35.224.177.1", "country": "USA", "subnet": "10.69.66", "server_ip": "10.69.66.1"},
}


def _live_servers():
    """Only nodes with a host (VM built). Pending nodes are left out
    of the /api/login `servers` map so the app shows no dead toggles."""
    return {k: v for k, v in SERVERS.items() if v.get("host")}


def _ss_configs():
    """No Shadowsocks on the GCP v2 node — return nothing.

    The old Vultr Shadowsocks servers (SS_PASSWORD_* env vars) are dead;
    the env vars are left in place, just no longer read here. MPT stays
    excluded, so no obfuscation configs are advertised to the app.
    """
    return {}

app = Flask(__name__)


def _load_customers():
    try:
        with open(CUSTOMERS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save_customers(data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = CUSTOMERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, CUSTOMERS_FILE)


def _load_announcements():
    try:
        with open(ANNOUNCEMENTS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def _save_announcements(data):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = ANNOUNCEMENTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, ANNOUNCEMENTS_FILE)


def _require_admin(data):
    return bool(ADMIN_SECRET) and data.get("admin_secret") == ADMIN_SECRET


@app.get("/health")
def health():
    return jsonify(ok=True, service="vpn-api")


@app.post("/api/login")
def login():
    """App login: {code, device_id} -> configs + subscription status.

    Device control: a code allows up to max_devices (default 1) unique
    devices. The first devices to log in bind automatically; further
    unique devices are rejected (403). Admin can raise max_devices or
    unbind via the admin endpoints.
    """
    data = request.get_json(force=True, silent=True) or {}
    code = (data.get("code") or "").strip()
    device_id = (data.get("device_id") or "").strip()
    customers = _load_customers()
    c = customers.get(code)
    if not c or not c.get("active"):
        return jsonify(ok=False, error="Invalid code."), 401
    exp = datetime.fromisoformat(c["expires_at"])
    now = datetime.now(timezone.utc)
    if now > exp:
        return jsonify(ok=False, error="Subscription expired."), 403

    # Migrate old single-device format
    if "device_ids" not in c:
        c["device_ids"] = [c.pop("device_id")] if c.get("device_id") else []
    max_devices = int(c.get("max_devices", 1))
    device_ids = c.get("device_ids", [])
    if device_id and device_id not in device_ids:
        if len(device_ids) >= max_devices:
            return jsonify(ok=False, error="This code has reached its device limit."), 403
        device_ids.append(device_id)
        c["device_ids"] = device_ids
        _save_customers(customers)

    # Port migration (2026-12-13): nodes moved WireGuard UDP
    # 51820 -> 443 (Myanmar providers block 51820; the old fleet
    # used 443). Rewrite stored configs on serve so codes issued
    # before the move keep working in the app.
    configs = {k: (v.replace(":51820", ":443") if isinstance(v, str) else v)
               for k, v in c.get("configs", {}).items()}
    days_left = (exp - now).days
    announcements = _load_announcements()
    latest = announcements[-1] if announcements else None
    return jsonify(ok=True, name=c.get("name"), expires_at=c["expires_at"],
                   days_left=days_left, configs=configs,
                   ss_configs=_ss_configs(),
                   servers={k: v["country"]
                            for k, v in _live_servers().items()},
                   announcement=latest)


@app.post("/api/admin/ssh-key")
def admin_ssh_key():
    """Disabled: vpn-api no longer provisions over SSH (Dec 2026 rewire).

    The subscription bot provisions peers via the node agent API; this
    service only stores records. Kept as a route so old callers get a
    clear error instead of a 404.
    """
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    return jsonify(ok=False, error="SSH provisioning disabled — use the subscription bot."), 410


@app.post("/api/admin/create")
def admin_create():
    """Disabled: direct provisioning over SSH is gone (Dec 2026 rewire).

    Provisioning now happens in the subscription bot via the node agent
    API; the bot then registers the code here with /api/admin/register.
    Kept as a route so old callers get a clear error instead of a 404.
    """
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    return jsonify(ok=False, error="direct provisioning disabled — use the subscription bot"), 410


@app.post("/api/admin/register")
def admin_register():
    """Register a customer that was provisioned elsewhere (no new peers).

    The subscription bot provisions WireGuard peers directly over SSH and
    issues VPN-xxxxxx codes, but the app can only log in with codes this
    API knows — so the bot registers each code here right after
    provisioning. The peers already exist on the servers; this only
    stores the record (code + configs + expiry) so /api/login can return
    the configs. Re-registering an existing code updates its record but
    keeps its device bindings.
    """
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    code = (data.get("code") or "").strip()
    configs = data.get("configs") or {}
    expires_at = (data.get("expires_at") or "").strip()
    if not code or not isinstance(configs, dict) or not configs:
        return jsonify(ok=False, error="code and configs are required."), 400
    try:
        datetime.fromisoformat(expires_at)
    except (ValueError, TypeError):
        return jsonify(ok=False, error="expires_at must be ISO format."), 400
    customers = _load_customers()
    existing = customers.get(code) or {}
    customers[code] = {
        "name": (data.get("name") or "customer"),
        "telegram_id": data.get("telegram_id"),
        "code": code,
        "created_at": existing.get("created_at")
                      or datetime.now(timezone.utc).isoformat(),
        "expires_at": expires_at,
        "days": data.get("days"),
        "ips": data.get("ips") or {},
        "client_pub": data.get("client_pub"),
        "configs": configs,
        "active": True,
        "trial": bool(data.get("trial")),
        "max_devices": existing.get("max_devices", 1),
        "device_ids": existing.get("device_ids", []),
    }
    _save_customers(customers)
    return jsonify(ok=True, code=code, expires_at=expires_at)


@app.post("/api/admin/renew")
def admin_renew():
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    customers = _load_customers()
    c = customers.get(data.get("code", ""))
    if not c:
        return jsonify(ok=False, error="Unknown code."), 404
    days = int(data.get("days", 30))
    exp = max(datetime.now(timezone.utc),
              datetime.fromisoformat(c["expires_at"]))
    c["expires_at"] = (exp + timedelta(days=days)).isoformat()
    c["active"] = True
    _save_customers(customers)
    return jsonify(ok=True, expires_at=c["expires_at"])


@app.post("/api/admin/revoke")
def admin_revoke():
    """Mark a code inactive so /api/login rejects it.

    NOTE — behaviour change (Dec 2026 rewire): this endpoint NO LONGER
    removes the WireGuard kernel peer. Kernel-peer removal is the
    subscription bot's job, via the node agent API (the bot mirrors its
    revokes to this service). A direct API revoke here only marks the
    stored record inactive; the peer stays on the node until the bot
    removes it. The record is kept (not deleted) so the code's ips and
    client_pub remain recoverable for migration.
    """
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    customers = _load_customers()
    c = customers.get(data.get("code", ""))
    if not c:
        return jsonify(ok=False, error="Unknown code."), 404
    c["active"] = False
    _save_customers(customers)
    return jsonify(ok=True)


@app.post("/api/admin/unbind")
def admin_unbind():
    """Clear all device bindings for a code (e.g. customer got new phones)."""
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    customers = _load_customers()
    c = customers.get(data.get("code", ""))
    if not c:
        return jsonify(ok=False, error="Unknown code."), 404
    c.pop("device_id", None)
    c["device_ids"] = []
    _save_customers(customers)
    return jsonify(ok=True, unbound=True)


@app.post("/api/admin/set_max_devices")
def admin_set_max_devices():
    """Set how many devices a code allows (e.g. customer buys 2-device plan)."""
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    customers = _load_customers()
    c = customers.get(data.get("code", ""))
    if not c:
        return jsonify(ok=False, error="Unknown code."), 404
    try:
        n = int(data.get("max_devices", 1))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="max_devices must be a number."), 400
    if n < 1:
        return jsonify(ok=False, error="max_devices must be >= 1."), 400
    c["max_devices"] = n
    _save_customers(customers)
    return jsonify(ok=True, max_devices=n)


@app.post("/api/admin/announce")
def admin_announce():
    """Post a broadcast announcement. All app users see it on next login."""
    data = request.get_json(force=True, silent=True) or {}
    if not _require_admin(data):
        return jsonify(ok=False, error="Unauthorized."), 403
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify(ok=False, error="Message is required."), 400
    announcements = _load_announcements()
    ann = {
        "id": secrets.token_urlsafe(8),
        "message": message,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    announcements.append(ann)
    # keep last 20
    _save_announcements(announcements[-20:])
    return jsonify(ok=True, announcement=ann)


@app.get("/api/admin/announcements")
def admin_announcements():
    if request.args.get("admin_secret") != ADMIN_SECRET or not ADMIN_SECRET:
        return jsonify(ok=False, error="Unauthorized."), 403
    return jsonify(ok=True, announcements=_load_announcements())


@app.get("/api/admin/list")
def admin_list():
    if request.args.get("admin_secret") != ADMIN_SECRET or not ADMIN_SECRET:
        return jsonify(ok=False, error="Unauthorized."), 403
    customers = _load_customers()
    out = [{"code": k, "name": v.get("name"), "expires_at": v.get("expires_at"),
            "active": v.get("active"),
            "device_ids": v.get("device_ids", []),
            "max_devices": v.get("max_devices", 1),
            "ips": v.get("ips") or {},
            "client_pub": v.get("client_pub")}
           for k, v in customers.items()]
    return jsonify(ok=True, customers=out)


# ---------- simple admin web forms (same-origin, secret-gated) ----------
# For operators who hold the ADMIN_SECRET (e.g. via the Railway dashboard)
# but have no JSON tooling handy. Same secret check as the JSON API; the
# page itself contains no data.

_ADMIN_PAGE = """<!doctype html>
<title>vpn-api admin</title>
<h1>Biggest VPN - vpn-api admin</h1>
<p>Direct provisioning is disabled — codes are created by the subscription bot
and registered here via /api/admin/register.</p>
<h2>1. Broadcast announcement</h2>
<form method="post" action="/admin/announce">
  <p><input type="password" name="admin_secret" placeholder="Admin secret" size="40"></p>
  <p><textarea name="message" rows="4" cols="64" placeholder="Message to all app users"></textarea></p>
  <p><button type="submit">Broadcast</button></p>
</form>
<h2>2. Set device limit for a code</h2>
<form method="post" action="/admin/set-max-devices">
  <p><input type="password" name="admin_secret" placeholder="Admin secret" size="40"></p>
  <p><input type="text" name="code" placeholder="Code" size="40"></p>
  <p><input type="number" name="max_devices" value="1" min="1"> devices</p>
  <p><button type="submit">Set limit</button></p>
</form>
"""


@app.get("/admin")
def admin_page():
    return _ADMIN_PAGE


def _form_admin_ok():
    return bool(ADMIN_SECRET) and request.form.get("admin_secret") == ADMIN_SECRET


@app.post("/admin/install-key")
def admin_install_key_form():
    # Disabled: SSH provisioning is gone (Dec 2026 rewire). Kept so old
    # callers get a clear message instead of a 404.
    if not _form_admin_ok():
        return "Unauthorized.", 403
    return "SSH provisioning disabled — use the subscription bot.", 410


@app.post("/admin/create-code")
def admin_create_code_form():
    # Disabled: direct provisioning is gone (Dec 2026 rewire). Kept so
    # old callers get a clear message instead of a 404.
    if not _form_admin_ok():
        return "Unauthorized.", 403
    return "Direct provisioning disabled — use the subscription bot.", 410


@app.post("/admin/announce")
def admin_announce_form():
    import html
    if not _form_admin_ok():
        return "Unauthorized.", 403
    message = (request.form.get("message") or "").strip()
    if not message:
        return "Message is required.", 400
    announcements = _load_announcements()
    ann = {
        "id": secrets.token_urlsafe(8),
        "message": message,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    announcements.append(ann)
    _save_announcements(announcements[-20:])
    return f"Broadcast sent: {html.escape(message)}"


@app.post("/admin/set-max-devices")
def admin_set_max_devices_form():
    import html
    if not _form_admin_ok():
        return "Unauthorized.", 403
    customers = _load_customers()
    c = customers.get((request.form.get("code") or "").strip(), "")
    if not c:
        return "Unknown code.", 404
    try:
        n = int(request.form.get("max_devices", 1))
    except ValueError:
        return "max_devices must be a number.", 400
    if n < 1:
        return "max_devices must be >= 1.", 400
    c["max_devices"] = n
    _save_customers(customers)
    return f"Code {html.escape(request.form.get('code','').strip())} now allows {n} device(s)."


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
