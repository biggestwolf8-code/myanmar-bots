"""WireGuard VPN - provisioning for the subscription bot.

Provisions a customer on the GCP v2 WireGuard node(s) via each node's
TLS agent API (https://<host>:8443), instead of the retired servers
(which were reached over SSH).

Per node the flow is:
  - generate one client keypair (reused on all nodes)
  - allocate the next free IP from the local customer file
  - GET /health for the node's LIVE server public key
  - POST /peers/add {client_pubkey, assigned_ip "<ip>/32"}
  - build the .conf (same format as vpn-v2 controller_bot.py:
    DNS = node server IP, MTU 1420, endpoint host:51820,
    PersistentKeepalive 25)

SERVERS is a generic dict of node entries (id -> host, country, subnet,
server_ip, cert) and can hold 1 or 4 nodes; every loop iterates it, so
adding a node is one dict entry. It holds all four countries now:
Singapore is live; Japan / UK / USA have host=None until their VMs
are built, and every loop skips a node with no host, so the live
node(s) keep selling while the rest are pending.

Customer records live in vpn_customers.json (under DATA_DIR when set,
else next to this file).
"""
import base64
import json
import os
from datetime import datetime, timedelta, timezone

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Railway volume support (same pattern as vpn-api): when DATA_DIR is set,
# the customer + trial files live there so they survive redeploys.
DATA_DIR = os.environ.get("DATA_DIR", "").strip() or BASE_DIR
CUSTOMERS_FILE = os.path.join(DATA_DIR, "vpn_customers.json")
TRIALS_FILE = os.path.join(DATA_DIR, "vpn_trials.json")

# Generic node list: one entry per WireGuard node, same schema each.
# Add a node by adding one entry here (id, host, country, subnet,
# server_ip, cert) — no logic change needed. Four countries: Singapore
# is live; Japan / UK / USA have host=None until their GCP VMs are
# built (certs arrive with them) and are skipped until then.
SERVERS = {
    "singapore": {"host": "34.143.232.211", "country": "Singapore",
                  "subnet": "10.66.66", "server_ip": "10.66.66.1",
                  "cert": "certs/sg-cert.pem"},
    "japan": {"host": "34.146.164.146", "country": "Japan",
              "subnet": "10.67.66", "server_ip": "10.67.66.1",
              "cert": "certs/jp-cert.pem"},
    "uk": {"host": "34.39.96.141", "country": "UK",
           "subnet": "10.68.66", "server_ip": "10.68.66.1",
           "cert": "certs/uk-cert.pem"},
    "usa": {"host": "35.224.177.1", "country": "USA",
            "subnet": "10.69.66", "server_ip": "10.69.66.1",
            "cert": "certs/us-cert.pem"},
}
AGENT_PORT = 8443
WG_PORT = 51820  # node WireGuard listen port (endpoint port)


# plan label -> days
TRIAL_PLAN = "7-Day Trial / 1 Device"
PLANS = {
    TRIAL_PLAN: 7,
    "1 Month / 1 Device": 30,
    "3 Months / 1 Device": 90,
    "6 Months / 1 Device": 180,
    "1 Year / 1 Device": 365,
}

# The WireGuard VPN Android app logs in through the vpn-api service
# (/api/login), which keeps its OWN customer store. A code issued here is
# unknown to the API until the bot registers it — without this, the app
# refuses every bot-issued code with "Invalid code." VPN_API_ADMIN_SECRET
# must be set on the bot service to the SAME value as the vpn-api
# service's ADMIN_SECRET env var. Registration is best-effort: if the
# API is unreachable or the secret is not set, provisioning still
# succeeds and the .conf delivery still works — only the app login is
# affected, and the caller is told via the "app_registered" flag.
VPN_API_BASE = os.environ.get(
    "VPN_API_BASE",
    "https://vpn-api-production-30d3.up.railway.app").strip().rstrip("/")
VPN_API_ADMIN_SECRET = os.environ.get("VPN_API_ADMIN_SECRET", "").strip()


def _api_post(path, payload, timeout=20):
    """POST JSON to the vpn-api. Returns (ok, parsed_json_or_error)."""
    import urllib.request
    req = urllib.request.Request(
        f"{VPN_API_BASE}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read().decode())
    except Exception as e:
        return False, str(e)


def register_app_code(code, record, configs):
    """Register a bot-provisioned customer with the vpn-api so the
    Android app can log in with this code. The peers already exist (the
    bot created them via the node agent API) — this only stores the code
    + configs + expiry in the API's store. Returns True on success,
    False (with a printed warning) otherwise."""
    if not VPN_API_ADMIN_SECRET:
        print("WARNING: VPN_API_ADMIN_SECRET not set — code", code,
              "not registered with the app API.")
        return False
    ok, resp = _api_post("/api/admin/register", {
        "admin_secret": VPN_API_ADMIN_SECRET,
        "code": code,
        "name": record.get("name"),
        "telegram_id": record.get("telegram_id"),
        "expires_at": record.get("expires_at"),
        "configs": configs,
        "client_pub": record.get("client_pub"),
        "ips": record.get("ips"),
        "trial": record.get("trial", False),
    })
    if not ok or not resp.get("ok"):
        print("WARNING: app API registration failed for", code, ":", resp)
        return False
    return True


def _api_renew_revoke(path, code, days=None):
    """Best-effort: mirror a renew/revoke in the API's store so the app
    login stays in step with the bot's own record."""
    if not VPN_API_ADMIN_SECRET:
        return
    payload = {"admin_secret": VPN_API_ADMIN_SECRET, "code": code}
    if days is not None:
        payload["days"] = days
    ok, resp = _api_post(path, payload)
    if not ok or not resp.get("ok"):
        print(f"WARNING: app API {path} failed for", code, ":", resp)


def _load_trials():
    try:
        with open(TRIALS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save_trials(data):
    tmp = TRIALS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, TRIALS_FILE)


def has_used_trial(telegram_id):
    return str(telegram_id) in _load_trials()


def mark_trial_used(telegram_id, code, expires_at):
    trials = _load_trials()
    trials[str(telegram_id)] = {
        "code": code, "expires_at": expires_at,
        "used_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_trials(trials)


def _load():
    try:
        with open(CUSTOMERS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save(data):
    tmp = CUSTOMERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, CUSTOMERS_FILE)


# ------------------------------------------------------- node agent client ---

def _node_live(node_id):
    """True when a node has a host (its VM exists). Nodes with
    host=None are pending — provision/revoke/resync skip them so a
    partial setup still sells the live nodes."""
    return bool(SERVERS[node_id].get("host"))


def _cert_path(node_id):
    """Absolute path of a node's pinned TLS cert (relative paths are
    resolved against this module's directory)."""
    cert = SERVERS[node_id]["cert"]
    return cert if os.path.isabs(cert) else os.path.join(BASE_DIR, cert)


def _agent_secret():
    """AGENT_API_SECRET from the environment only. Raises loudly when it
    is missing — provisioning must never proceed without auth, and must
    never fall back to unverified TLS."""
    secret = os.environ.get("AGENT_API_SECRET", "").strip()
    if not secret:
        raise RuntimeError(
            "AGENT_API_SECRET is not set — cannot talk to the VPN node "
            "agent. Set it to the same value as the node's agent secret.")
    return secret


def _agent_request(node_id, method, path, payload=None, timeout=10):
    """One authenticated call to a node's agent API.

    Returns (ok, data, status): on success data is the parsed JSON (or
    raw text when the body is not JSON); on an HTTP error data is an
    error string and status is the HTTP code; on a transport error
    status is None. TLS is always verified against the node's pinned
    cert file — TLS verification is never skipped.
    """
    info = SERVERS[node_id]
    if not info.get("host"):
        raise RuntimeError(
            f"Node {node_id} has no host configured yet — its VM has "
            "not been built. Skipped by the callers; this is only "
            "reached if a caller forgets the check.")
    cert = _cert_path(node_id)
    if not os.path.exists(cert):
        raise RuntimeError(
            f"Node TLS cert missing for {node_id}: {cert} — copy the "
            "node's cert.pem to certs/ before provisioning.")
    url = f"https://{info['host']}:{AGENT_PORT}{path}"
    headers = {"x-api-key": _agent_secret()}
    try:
        if method == "GET":
            r = requests.get(url, headers=headers, verify=cert,
                             timeout=timeout)
        else:
            r = requests.post(url, json=payload, headers=headers,
                              verify=cert, timeout=timeout)
    except requests.RequestException as e:
        return False, str(e), None
    if r.status_code >= 400:
        return False, f"HTTP {r.status_code}: {r.text.strip()}", r.status_code
    try:
        return True, r.json(), r.status_code
    except ValueError:
        return True, r.text, r.status_code


def _agent_get(node_id, path, timeout=10):
    return _agent_request(node_id, "GET", path, timeout=timeout)


def _agent_post(node_id, path, payload, timeout=10):
    return _agent_request(node_id, "POST", path, payload=payload,
                          timeout=timeout)


def _next_ip(node_id):
    """Next free client IP in the node's subnet, from the LOCAL customer
    file only.

    The agent has no peer-list endpoint (only an active_peers COUNT in
    /health), so no live check is possible here. Collisions are prevented
    by splitting the subnet instead: this shop allocates .2-.127, while
    the vpn-v2 controller allocates .128-.254, so the two allocators
    never hand out the same address. Gateway .1 is reserved.
    """
    used = {SERVERS[node_id]["server_ip"]}
    for cust in _load().values():
        ip = (cust.get("ips") or {}).get(node_id)
        if ip:
            used.add(ip)
    base = SERVERS[node_id]["subnet"]
    for i in range(2, 128):
        cand = f"{base}.{i}"
        if cand not in used:
            return cand
    return None


def _build_config(client_priv, ip, server_pub, node_id):
    """Client .conf in the vpn-v2 controller's exact format."""
    info = SERVERS[node_id]
    return (
        "[Interface]\n"
        f"PrivateKey = {client_priv}\n"
        f"Address = {ip}/32\n"
        f"DNS = {info['server_ip']}\n"
        "MTU = 1420\n\n"
        "[Peer]\n"
        f"PublicKey = {server_pub}\n"
        f"Endpoint = {info['host']}:{WG_PORT}\n"
        "AllowedIPs = 0.0.0.0/0, ::/0\n"
        "PersistentKeepalive = 25\n")


def provision(name, telegram_id, plan_label, expires_at=None):
    """Create a VPN customer on every live node in SERVERS.

    Nodes with no host yet (VM not built) are skipped cleanly — the
    customer still gets configs for every live node, and the returned
    "countries" lists only the nodes actually provisioned.

    expires_at (ISO string or datetime, optional) overrides the usual
    now + plan days — for later migration use; when omitted the expiry
    is computed from the plan as before.

    Returns (ok, result): result is a dict with code, configs,
    expires_at, countries, app_registered on success, or an error
    string on failure. On any live-node failure nothing is saved — the
    caller never gets a half-provisioned customer.
    """
    days = PLANS.get(plan_label)
    if not days:
        return False, f"Unknown plan: {plan_label}"
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PrivateKey)
        from cryptography.hazmat.primitives import serialization
    except ImportError:
        return False, "cryptography lib not installed."

    priv = X25519PrivateKey.generate()
    raw_priv = priv.private_bytes(serialization.Encoding.Raw,
                                  serialization.PrivateFormat.Raw,
                                  serialization.NoEncryption())
    raw_pub = priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    client_priv = base64.b64encode(raw_priv).decode()
    client_pub = base64.b64encode(raw_pub).decode()

    now = datetime.now(timezone.utc)
    if expires_at is None:
        expiry = (now + timedelta(days=days)).isoformat()
    elif isinstance(expires_at, datetime):
        expiry = expires_at.isoformat()
    else:
        expiry = str(expires_at)

    ips, configs = {}, {}
    added = []  # nodes whose peer was already added, for rollback
    try:
        for node_id, info in SERVERS.items():
            if not _node_live(node_id):
                print(f"Skipping {node_id}: no host yet (VM not built).")
                continue
            ip = _next_ip(node_id)
            if not ip:
                raise RuntimeError(f"No free IPs on {node_id}.")
            ok, health, _status = _agent_get(node_id, "/health")
            if not ok:
                raise RuntimeError(f"{node_id}: {health}")
            if not isinstance(health, dict):
                raise RuntimeError(f"{node_id}: /health returned "
                                   "an unexpected response.")
            server_pub = health.get("server_public_key")
            if not server_pub:
                raise RuntimeError(f"{node_id}: /health returned no "
                                   "server_public_key.")
            ok, resp, _status = _agent_post(
                node_id, "/peers/add",
                {"client_pubkey": client_pub,
                 "assigned_ip": f"{ip}/32"})
            if not ok:
                raise RuntimeError(f"{node_id}: {resp}")
            added.append(node_id)
            ips[node_id] = ip
            configs[node_id] = _build_config(client_priv, ip,
                                             server_pub.strip(), node_id)
    except RuntimeError as e:
        # Roll back any peers already added so no half-provisioned
        # customer is left on a node. Best-effort; the local record
        # is NOT saved.
        for node_id in added:
            try:
                _agent_post(node_id, "/peers/remove",
                            {"client_pubkey": client_pub})
            except Exception:
                pass
        return False, str(e)

    if not configs:
        # Every node is still pending (no host) — never save a
        # customer with zero configs.
        return False, "No VPN nodes are live yet — try again later."

    customers = _load()
    # simple numeric code, easier to read over chat than token_urlsafe
    import random
    code = f"VPN-{random.randint(100000, 999999)}"
    while code in customers:
        code = f"VPN-{random.randint(100000, 999999)}"
    customers[code] = {
        "name": name, "telegram_id": str(telegram_id), "plan": plan_label,
        "created_at": now.isoformat(),
        "expires_at": expiry,
        "ips": ips, "client_pub": client_pub, "active": True,
        "trial": plan_label == TRIAL_PLAN,
    }
    _save(customers)
    # Register with the vpn-api so the Android app accepts this code.
    # The peers already exist; this only stores the code + configs there.
    app_registered = register_app_code(code, customers[code], configs)
    return True, {"code": code, "configs": configs,
                  "expires_at": customers[code]["expires_at"],
                  "countries": [SERVERS[s]["country"] for s in configs],
                  "app_registered": app_registered}


def revoke(code):
    """Remove a customer's peers from every node it has an IP on, then
    delete the local record.

    A remove failure (e.g. the peer is already gone — the agent answers
    404/500 for a missing peer — or the node is unreachable) is
    non-fatal: it is recorded in the returned errors list, but the
    local record is deleted either way and the call still returns True.
    """
    customers = _load()
    cust = customers.pop(code, None)
    if not cust:
        return False, "Unknown code."
    errors = []
    for node_id in SERVERS:
        if not _node_live(node_id):
            continue  # pending node: no peer could exist there
        if node_id not in (cust.get("ips") or {}):
            continue
        try:
            ok, resp, _status = _agent_post(
                node_id, "/peers/remove",
                {"client_pubkey": cust.get("client_pub")})
        except RuntimeError as e:
            errors.append(f"{node_id}: {e}")
            continue
        if not ok:
            errors.append(f"{node_id}: {resp}")
    _save(customers)
    # Drop the API record too, so the app login stops accepting the code
    # (the peers are already gone, so the tunnel is dead either way).
    _api_renew_revoke("/api/admin/revoke", code)
    return True, errors


def renew(code, days):
    """Extend a subscription. The existing .conf files keep working —
    only the expiry date changes. Returns (ok, new_expires_at_or_error)."""
    customers = _load()
    cust = customers.get(code)
    if not cust:
        return False, "Unknown code."
    days = int(days)
    exp = max(datetime.now(timezone.utc),
              datetime.fromisoformat(cust["expires_at"]))
    new_exp = exp + timedelta(days=days)
    cust["expires_at"] = new_exp.isoformat()
    cust["active"] = True
    _save(customers)
    # Keep the app's days-left in step with the new expiry.
    _api_renew_revoke("/api/admin/renew", code, days=days)
    return True, new_exp.isoformat()


def resync_peers():
    """Re-add kernel peers after a node reboot (the reboot healer).

    The server keypair is persisted on disk, so customer .conf files
    stay valid across reboots — only the kernel peers are lost. For
    each node: GET /health; if active_peers is 0 while the local file
    still has active customers on that node, re-add every one of them
    via POST /peers/add (stored client_pub + stored IP). If the node
    already reports peers, nothing is re-added (the agent reports only
    a count, so which peers are missing cannot be told from here).

    Returns {node_id: {"readded": n, "errors": [...]}}.
    """
    customers = _load()
    result = {}
    for node_id in SERVERS:
        if not _node_live(node_id):
            # Pending node (VM not built): nothing to re-add, and no
            # error — a partial setup resyncs only the live nodes.
            result[node_id] = {"readded": 0, "errors": []}
            continue
        readded, errors = 0, []
        try:
            ok, health, _status = _agent_get(node_id, "/health")
        except RuntimeError as e:
            result[node_id] = {"readded": 0, "errors": [str(e)]}
            continue
        if not ok:
            result[node_id] = {"readded": 0, "errors": [str(health)]}
            continue
        peers = health.get("active_peers", 0) if isinstance(health, dict) else 0
        if peers:
            result[node_id] = {"readded": 0, "errors": []}
            continue
        for code, cust in customers.items():
            if not cust.get("active"):
                continue
            ip = (cust.get("ips") or {}).get(node_id)
            if not ip or not cust.get("client_pub"):
                continue
            try:
                ok, resp, _status = _agent_post(
                    node_id, "/peers/add",
                    {"client_pubkey": cust["client_pub"],
                     "assigned_ip": f"{ip}/32"})
            except RuntimeError as e:
                errors.append(f"{code}: {e}")
                continue
            if ok:
                readded += 1
            else:
                errors.append(f"{code}: {resp}")
        result[node_id] = {"readded": readded, "errors": errors}
    return result


def expire_due_trials():
    """Revoke every trial whose expiry has passed.

    Returns a list of {code, telegram_id, name, errors} for the customers
    revoked, so the caller can notify them. Paid plans are never touched
    here — only records flagged trial=True.
    """
    now = datetime.now(timezone.utc)
    due = []
    for code, cust in _load().items():
        if not cust.get("trial") or not cust.get("active"):
            continue
        try:
            exp = datetime.fromisoformat(cust["expires_at"])
        except (ValueError, TypeError):
            continue
        if exp <= now:
            due.append((code, cust))
    revoked = []
    for code, cust in due:
        ok, errors = revoke(code)
        if ok:
            revoked.append({"code": code,
                            "telegram_id": cust.get("telegram_id"),
                            "name": cust.get("name"), "errors": errors})
    return revoked


def list_trials():
    return {k: v for k, v in _load().items() if v.get("trial")}


def get(code):
    return _load().get(code)


def list_active():
    return {k: v for k, v in _load().items() if v.get("active")}
