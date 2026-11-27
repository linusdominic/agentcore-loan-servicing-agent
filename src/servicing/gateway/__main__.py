from __future__ import annotations

import os

import uvicorn

from servicing.gateway.app import create_app

if __name__ == "__main__":
    # Inside a container; docker-compose.yml publishes the port on loopback only.
    bind = "0.0.0.0"  # noqa: S104
    uvicorn.run(create_app(), host=bind, port=int(os.environ.get("PORT", "8081")), log_level="warning")
