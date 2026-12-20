"""`python -m app` — run the hub natively on Linux / macOS / Windows."""
import os

from . import envfile


def main() -> None:
    envfile.load(os.environ.get("PFH_ENV_FILE"))  # before config is imported
    import uvicorn

    from .main import app
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8080") or 8080),
                proxy_headers=True, forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))


if __name__ == "__main__":
    main()
