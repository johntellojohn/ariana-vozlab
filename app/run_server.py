"""Native server launcher with automatic HTTPS/WSS when certs exist in ./nginx/certs."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import uvicorn

from app.config import get_settings

logger = logging.getLogger("uvicorn.error")


def main() -> None:
    settings = get_settings()
    base_dir = Path(__file__).resolve().parent.parent
    cert_file = Path(os.environ.get("VOZLAB_SSL_CERTFILE", base_dir / "nginx" / "certs" / "fullchain.pem"))
    key_file = Path(os.environ.get("VOZLAB_SSL_KEYFILE", base_dir / "nginx" / "certs" / "key.pem"))
    ssl_disabled = os.environ.get("VOZLAB_SSL_DISABLED", "").strip().lower() in ("1", "true", "yes")

    kwargs: dict = {
        "app": "app.main:app",
        "host": os.environ.get("HOST", "0.0.0.0"),
        "port": int(settings.port),
        "workers": max(1, int(settings.workers)),
    }

    if not ssl_disabled and cert_file.is_file() and key_file.is_file():
        kwargs["ssl_certfile"] = str(cert_file)
        kwargs["ssl_keyfile"] = str(key_file)
        logger.info("[vozlab:boot] Iniciando HTTPS/WSS nativo en puerto %s", settings.port)
    else:
        logger.info("[vozlab:boot] Certificados SSL no encontrados en %s; iniciando HTTP en puerto %s", cert_file.parent, settings.port)

    uvicorn.run(**kwargs)


if __name__ == "__main__":
    main()
