# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 1.1.x   | ✅ |
| 1.0.x   | ❌ |

## Reporting a vulnerability

Please **do not** open a public issue for security problems. Contact the maintainer
privately (Telegram `@DarkSky07` or an email address listed on the GitHub profile)
with:

- affected version / commit,
- steps to reproduce,
- impact assessment (data loss, privilege escalation, payment bypass, ...).

You can expect an initial response within 72 hours. Please give us reasonable time
to release a fix before public disclosure.

## Security model (what this bot assumes)

- **Fail-closed licensing.** VIP features require a valid Ed25519-signed token
  (`TNT1.<b64url payload>.<b64url signature>`) verified with `LICENSE_PUBLIC_KEY`, or
  server-side verification via `LICENSE_SERVER_URL`. Without either, every key is
  rejected. The signing private key must live only on the vendor's machine.
- **Secrets at rest.** Panel passwords/API tokens and gateway/IPN secrets are encrypted
  with Fernet. The key comes from `SECRET_ENCRYPTION_KEY` or a `0600` file in
  `SECRETS_DIR`. Losing it makes stored secrets unreadable; leaking it compromises all
  of them — store it in a secret manager and back it up together with the database.
- **Payments.** A payment is only marked paid after a direct gateway API verification or
  an explicit admin approval of a manual receipt. Browser returns are never trusted.
  Settlement is atomic and guarded by a unique `(gateway, provider_ref)` index.
- **Receipts.** Manual references are stored unverified until an admin approves them, so
  a rejected receipt can be resubmitted legitimately.
- **Admin security.** Admin commands that handle credentials are deleted from the chat
  after processing and are refused in group chats. All admin actions are authorized via
  `ADMIN_ID` / `ADMIN_IDS` and audited (`reviewed_by`, `reviewed_at`, `reject_reason`).
- **Rate limiting.** Per-user sliding-window limiter protects against callback spam.

## Deployment checklist

1. `BOT_TOKEN`, `ADMIN_ID`, and (recommended) `ADMIN_IDS` set; bot only reachable by you.
2. `SECRET_ENCRYPTION_KEY` set from a secret manager, not auto-generated, and backed up.
3. `BACKUP_PASSWORD` (or `BACKUP_KEY`) set so encrypted backups are restorable off-site.
4. HTTPS with a valid certificate in front of `PUBLIC_BASE_URL`; never disable TLS
   verification for panel/gateway connections.
5. Database file `0600`, owned by the service user; run as an unprivileged user
   (the provided Dockerfile/systemd unit already do this).
6. Keep `python-telegram-bot`, `httpx`, `cryptography` and `SQLAlchemy` patched.
7. Review policies (terms/privacy/refund) in the admin panel and align them with your
   local regulations before selling.
