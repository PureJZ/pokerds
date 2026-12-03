#!/usr/bin/env python3
"""Generate a private hosted-demo configuration. Requires Docker, not Caddy locally."""
import argparse
import getpass
import os
from pathlib import Path
import re
import secrets
import subprocess


ROOT = Path(__file__).resolve().parent.parent
IMAGE = "caddy:2.10-alpine"


def valid_domain(domain):
    return (len(domain)<=253 and "." in domain and
            all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?",label)
                for label in domain.split(".")) and not domain.split(".")[-1].isdigit())


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("domain", help="DNS hostname only, e.g. poker.example.org")
    args=parser.parse_args()
    domain=args.domain.lower()
    if not valid_domain(domain):parser.error("Enter a DNS hostname, not an IP, URL or path")
    out=ROOT/".env.hosted"
    if out.exists():parser.error(".env.hosted exists; preserve it or explicitly remove it to rotate credentials")
    password=getpass.getpass("Demo password (at least 16 characters; share privately): ")
    if len(password)<16 or len(password.encode())>72 or "\n" in password:
        parser.error("Password must be at least 16 characters, at most 72 UTF-8 bytes, no newline")
    if password!=getpass.getpass("Confirm demo password: "):parser.error("Passwords do not match")
    hashed=subprocess.run(["docker","run","--rm","-i",IMAGE,"caddy","hash-password",
                           "--algorithm","bcrypt","--bcrypt-cost","10"],input=password+"\n",
                           capture_output=True,text=True,check=True).stdout.strip()
    if not re.fullmatch(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}",hashed):
        raise RuntimeError("Unexpected Caddy password hash")
    # Single quotes in a Compose env file prevent dollar-sign interpolation.
    contents="\n".join([
        "POKERDS_DOMAIN="+domain,
        "POKERDS_PUBLIC_URL=https://"+domain,
        "POKERDS_WORKER_KEY="+secrets.token_hex(32),
        "POKERDS_ADMIN_TOKEN="+secrets.token_hex(32),
        "POKERDS_DEMO_HASH='"+hashed+"'",
        "POKERDS_PORT=8080",
        "COMPOSE_PROJECT_NAME=pokerds-hosted",
        ""])
    fd=os.open(out,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w") as stream:stream.write(contents)
    print("Created private .env.hosted; username: player")
    print("Run make hosted-up after DNS and firewall are configured.")


if __name__=="__main__":main()
