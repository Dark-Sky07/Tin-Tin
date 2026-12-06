"""
Vendor-side Ed25519 license issuer CLI (run OUTSIDE customer bot deployments).

Generate a vendor keypair:
    python -m app.tools.license_cli gen-keys --out-dir ./vendor-keys

Issue a signed TNT1 license:
    python -m app.tools.license_cli issue \
        --private-key ./vendor-keys/ed25519_private.pem \
        --license-id LIC-2026-0001 --days 365 [--hwid <32-hex>] [--customer name]

Put ONLY `ed25519_public.pem` content into the bot's LICENSE_PUBLIC_KEY.
Never copy `ed25519_private.pem` to a customer server or commit it to Git.
"""
import argparse
import os
import sys
import time
import uuid
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.licensing import sign_license


def gen_keys(out_dir: str) -> int:
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    priv_path = directory / "ed25519_private.pem"
    pub_path = directory / "ed25519_public.pem"
    if priv_path.exists() or pub_path.exists():
        print("Refusing to overwrite existing key files in", directory, file=sys.stderr)
        return 1
    private_key = Ed25519PrivateKey.generate()
    priv_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    fd = os.open(str(priv_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(priv_bytes)
    pub_path.write_bytes(pub_bytes)
    os.chmod(pub_path, 0o644)
    print(f"Private key (KEEP SECRET): {priv_path}")
    print(f"Public key (set as LICENSE_PUBLIC_KEY):\n{pub_bytes.decode()}")
    return 0


def issue(args: argparse.Namespace) -> int:
    priv_bytes = Path(args.private_key).read_bytes()
    private_key = serialization.load_pem_private_key(priv_bytes, password=None)
    if not isinstance(private_key, Ed25519PrivateKey):
        print("Private key must be Ed25519.", file=sys.stderr)
        return 1
    now = int(time.time())
    payload = {
        "v": 1,
        "lid": args.license_id or f"LIC-{uuid.uuid4().hex[:12].upper()}",
        "edition": "VIP",
        "issued_at": now,
        "expires_at": now + args.days * 86400,
        "features": args.features.split(",") if args.features else ["*"],
    }
    if args.customer:
        payload["customer"] = args.customer
    if args.hwid:
        payload["hwid"] = args.hwid.strip().lower()
    token = sign_license(payload, private_key)
    print(token)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TinTin vendor license issuer (Ed25519)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen-keys", help="Generate vendor Ed25519 keypair")
    g.add_argument("--out-dir", default="./vendor-keys")
    i = sub.add_parser("issue", help="Issue a signed TNT1 license token")
    i.add_argument("--private-key", required=True)
    i.add_argument("--license-id", default="")
    i.add_argument("--days", type=int, default=365)
    i.add_argument("--hwid", default="")
    i.add_argument("--customer", default="")
    i.add_argument("--features", default="", help="Comma-separated feature flags; default '*'")
    args = parser.parse_args(argv)
    if args.cmd == "gen-keys":
        return gen_keys(args.out_dir)
    if args.days <= 0:
        print("--days must be positive", file=sys.stderr)
        return 1
    return issue(args)


if __name__ == "__main__":
    raise SystemExit(main())
