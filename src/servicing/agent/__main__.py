from __future__ import annotations

from servicing.agent.app import app, get_service

if __name__ == "__main__":
    get_service()  # fail at start-up, not on the first request, if the configuration is wrong
    # Inside a container; docker-compose.yml publishes the port on loopback only.
    bind = "0.0.0.0"  # noqa: S104
    app.run(port=8080, host=bind)
