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
