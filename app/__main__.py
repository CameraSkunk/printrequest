"""Entry point.

  python -m app                    run migrations, create the admin if configured, start the server
  python -m app create-admin       interactively create an admin account
  python -m app reset-password     interactively reset someone's password
  python -m app version            print the version
"""

from __future__ import annotations

import argparse
import getpass
import logging
import sys

from sqlalchemy import select

from .config import settings
from .version import __version__

log = logging.getLogger("printrequest")


def bootstrap_admin() -> None:
    from .db import SessionLocal
    from .models import User
    from .security import hash_password, validate_password

    with SessionLocal() as db:
        if db.scalar(select(User).where(User.is_admin.is_(True))):
            return
        if not (settings.admin_email and settings.admin_password):
            log.warning("No admin account exists. Set ADMIN_EMAIL and ADMIN_PASSWORD, "
                        "or run: docker compose exec printrequest python -m app create-admin")
            return
        if err := validate_password(settings.admin_password):
            log.error("ADMIN_PASSWORD rejected: %s", err)
            return
        existing = db.scalar(select(User).where(User.email == settings.admin_email))
        if existing:
            existing.is_admin = True
        else:
            db.add(User(email=settings.admin_email, display_name=settings.admin_name,
                        password_hash=hash_password(settings.admin_password), is_admin=True))
        db.commit()
        log.info("Created admin account %s", settings.admin_email)


def _prompt_password() -> str:
    from .security import validate_password

    while True:
        pw = getpass.getpass("Password: ")
        if err := validate_password(pw, getpass.getpass("Confirm password: ")):
            print(err)
            continue
        return pw


def create_admin() -> None:
    from .db import SessionLocal
    from .models import User
    from .security import hash_password

    email = input("Admin email: ").strip().lower()
    name = input("Display name: ").strip() or "Admin"
    pw = _prompt_password()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user:
            user.is_admin, user.password_hash = True, hash_password(pw)
            user.session_version += 1
        else:
            db.add(User(email=email, display_name=name, password_hash=hash_password(pw), is_admin=True))
        db.commit()
    print(f"Admin {email} is ready.")


def reset_password() -> None:
    from .db import SessionLocal
    from .models import User
    from .security import hash_password

    email = input("Email of the account: ").strip().lower()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        if not user:
            sys.exit("No such user.")
        user.password_hash = hash_password(_prompt_password())
        user.session_version += 1
        db.commit()
    print("Password updated.")


def serve() -> None:
    import uvicorn

    from .migrate import upgrade

    log.info("Print Requests v%s starting", __version__)
    if settings.forwarded_allow_ips.strip() in ("", "*"):
        log.warning("FORWARDED_ALLOW_IPS is '*': proxy headers are trusted from any address. "
                    "Set it to your reverse proxy's IP and cloudflared's (e.g. FORWARDED_ALLOW_IPS=192.168.10.2,192.168.10.3).")
    upgrade()
    bootstrap_admin()
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        # Proxy headers are handled by app.proxy.TrustedProxyMiddleware instead.
        proxy_headers=False,
        log_level=settings.log_level,
        server_header=False,
    )


def main() -> None:
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="python -m app")
    parser.add_argument("command", nargs="?", default="serve",
                        choices=["serve", "migrate", "create-admin", "reset-password", "version"])
    cmd = parser.parse_args().command
    if cmd == "version":
        print(__version__)
        return
    from .migrate import upgrade

    upgrade()
    {"serve": serve, "migrate": lambda: None, "create-admin": create_admin,
     "reset-password": reset_password}[cmd]()


if __name__ == "__main__":
    main()
