"""Deployment preflight: python -m app.tools.doctor [--json]

Runs the same checks as the admin "/diagnose" screen without touching Telegram.
Exit code: 0 = healthy/warnings only, 1 = at least one blocking failure.
"""
import argparse
import json
import sys

from app.config import settings
from app.database import init_db
from app.services.health import build_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TinTin VPN Bot self-diagnostics")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--no-migrate", action="store_true", help="skip running DB migrations")
    args = parser.parse_args(argv)

    if not args.no_migrate:
        init_db()
    report = build_report()
    if args.json:
        print(json.dumps({"version": settings.VERSION, **report.as_dict()}, ensure_ascii=False, indent=2))
    else:
        plain = report.render().replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", "")
        print(f"TinTin VPN Bot v{settings.VERSION} — preflight\n")
        print(plain)
    return 0 if report.worst != "fail" else 1


if __name__ == "__main__":
    sys.exit(main())
