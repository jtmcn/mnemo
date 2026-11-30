"""Settings and bearer-token auth for serving the MCP server over HTTP."""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastmcp.server.auth import AccessToken, TokenVerifier

if TYPE_CHECKING:
    from fastmcp import FastMCP

MCP_PATH = "/mcp"
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8765


class HttpConfigError(ValueError):
    """HTTP settings are missing or invalid; the message is shown to the user."""


@dataclass(frozen=True)
class HttpSettings:
    host: str
    port: int
    token: str = field(repr=False)


def _resolve_port(port: int | None) -> int:
    if port is not None:
        source, value = "--port", str(port)
    else:
        raw = os.environ.get("MNEMO_HTTP_PORT", "").strip()
        if not raw:
            return DEFAULT_HTTP_PORT
        source, value = "MNEMO_HTTP_PORT", raw
    try:
        parsed = int(value)
    except ValueError:
        parsed = 0
    if not 1 <= parsed <= 65535:
        raise HttpConfigError(f"{source}={value!r} is not a port number (1-65535).")
    return parsed


def load_http_settings(host: str | None = None, port: int | None = None) -> HttpSettings:
    """Resolve HTTP settings: flag, else environment, else default."""
    token = os.environ.get("MNEMO_AUTH_TOKEN", "").strip()
    if not token:
        raise HttpConfigError(
            "MNEMO_AUTH_TOKEN must be set to serve over HTTP. "
            "Generate one with: openssl rand -hex 32"
        )
    return HttpSettings(
        host=host or os.environ.get("MNEMO_HTTP_HOST", "").strip() or DEFAULT_HTTP_HOST,
        port=_resolve_port(port),
        token=token,
    )


class BearerTokenVerifier(TokenVerifier):
    """Accepts exactly one shared token, compared in constant time."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._token = token.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(token.encode(), self._token):
            return None
        return AccessToken(token=token, client_id="mnemo", scopes=[])


def http_kwargs() -> dict[str, Any]:
    """Kwargs shared by mcp.http_app() and mcp.run(transport="http")."""
    # The bearer token already defeats DNS rebinding; Host checks would only reject tailscale serve.
    return {"path": MCP_PATH, "host_origin_protection": False}


def configure_auth(server: FastMCP, settings: HttpSettings) -> None:
    server.auth = BearerTokenVerifier(settings.token)
