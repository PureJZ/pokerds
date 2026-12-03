# Trusted deployment guide

The public repository is source code, not a public hosting service.

## Local SSH forwarding (recommended on campus)
Keep gateway and worker bound to 127.0.0.1. Each authorized player creates their own SSH tunnel to the same gateway host, on the same local port:
```sh
ssh -N -L 8080:localhost:8080 USER@HOST
```

## Authorized HTTPS reverse proxy
Only if campus administrators permit it, provision a DNS name and a TLS reverse proxy on a server you control. Example Caddyfile (replace the example domain):

```
poker.example.org {
    reverse_proxy 127.0.0.1:8080
}
```

Start gateway with POKERDS_PUBLIC_URL=https://poker.example.org. Configure unique strong POKERDS_ADMIN_TOKEN and POKERDS_WORKER_KEY values outside the repository. The latter must match on every worker and gateway. Keep worker ports firewalled, use private network connectivity and encrypted transport between machines where available, and restrict access to the proxy to authorized players. Add rate limiting and resource limits before broad public access; the stdlib thread-per-connection server is not hardened for Internet-scale untrusted traffic. Seat tokens are bearer credentials sent over HTTP unless terminated by HTTPS; do not share them. There is no account authentication or payment system.

Neither the sample domain nor the Caddy configuration provisions a real host or certificate by itself.

## Hosted class demo (recommended)

Use an authorized Ubuntu VPS with Docker Engine and the Compose v2 plugin. Start with roughly 2 vCPU / 4 GB RAM for a small demo; this is a sizing estimate, not a benchmark. Point a DNS A record (e.g. poker.example.org) at its public IPv4 address, and allow TCP 80 and 443 plus restricted SSH. Do not publish worker or etcd ports. Avoid exposing a school machine unless the school explicitly permits it.

```sh
git clone https://github.com/PureJZ/pokerds.git
cd pokerds
python3 deploy/setup_hosted.py poker.example.org
make hosted-up
make hosted-status
```

Replace poker.example.org with your own hostname. The setup prompts for a shared demo password and generates the worker secret and bcrypt password hash in a mode-0600 gitignored .env.hosted file. Caddy obtains/renews HTTPS certificates automatically when DNS and inbound ports are correct. Visit https://YOUR_HOST, sign in with username player and the password you selected. Invite links use this domain; share the password separately. Browser authentication is at the edge, not an individual user account. The /admin UI supports authenticated read-only inspection in quorum mode. Its token is generated in .env.hosted (POKERDS_ADMIN_TOKEN); keep it separate from the player password. Metrics are local to the responding gateway, not cluster-wide aggregates. If upgrading an older .env.hosted file, append POKERDS_ADMIN_TOKEN with a fresh random secret before restarting. Quorum mode does not support admin migration.

The hosted override adds service restart policies, HTTPS edge authentication, global request/connection limits at Nginx and persistent certificate storage. The loopback-only port 8080 remains for trusted local operations and bypasses edge authentication, so never expose or tunnel that port to untrusted users. etcd is not published; its internal traffic is unencrypted. Do not advertise the shared credentials publicly. This is an invite-only, single-VM teaching demo, not production or high availability against whole-host loss.

To update:
```sh
git pull --ff-only origin main
make hosted-up
make hosted-status
```
Updates can briefly interrupt connections. Normal `make hosted-down` preserves etcd volumes. Never use down -v with games you need. For troubleshooting use make hosted-logs. Do not commit .env.hosted, state databases or private keys.
