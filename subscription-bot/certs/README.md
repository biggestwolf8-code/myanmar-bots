# Node TLS certs (pinned by the subscription bot's agent client)

One pinned cert per VPN node. The bot verifies each node's agent API
(https://<host>:8443) against that node's cert file — TLS verification
is never skipped.

| Node | Cert file | Host | Status |
|------|-----------|------|--------|
| singapore | `sg-cert.pem` | 34.143.232.211 | Live |
| japan | `jp-cert.pem` | 34.146.164.146 | Live |
| uk | `uk-cert.pem` | 34.39.96.141 | Live |
| usa | `us-cert.pem` | 35.224.177.1 | Live |

All four certs are the nodes' own self-signed agent certs, collected
from each VM after it was built and verified by fingerprint. Until a
node's cert file and host are both in place, the bot skips that node
(see `SERVERS` in `vpn.py`) and keeps selling the live nodes.
