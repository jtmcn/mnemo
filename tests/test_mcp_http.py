"""Tests for serving the MCP server over HTTP: settings, auth, host checks."""

import logging
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from mnemo.mcp.http import (
    HttpConfigError,
    HttpSettings,
    configure_auth,
    http_kwargs,
    load_http_settings,
)
from mnemo.mcp.server import mcp

TOKEN = "abc"
_HTTP_ENV = ("MNEMO_AUTH_TOKEN", "MNEMO_HTTP_HOST", "MNEMO_HTTP_PORT")
_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}


@pytest.fixture(autouse=True)
def _isolate_http(monkeypatch):
    for name in _HTTP_ENV:
        monkeypatch.delenv(name, raising=False)
    yield
    mcp.auth = None


def _settings() -> HttpSettings:
    return HttpSettings(host="127.0.0.1", port=8765, token=TOKEN)


def _initialize(settings: HttpSettings, headers: dict[str, str]) -> int:
    configure_auth(mcp, settings)
    app = mcp.http_app(**http_kwargs())
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.post(
            "/mcp",
            json=_INITIALIZE,
            headers={"Accept": "application/json, text/event-stream", **headers},
        )
    return response.status_code


class TestLoadHttpSettings:
    def test_missing_token_raises(self):
        with pytest.raises(HttpConfigError, match="MNEMO_AUTH_TOKEN"):
            load_http_settings()

    def test_blank_token_counts_as_missing(self, monkeypatch):
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", "  \n")
        with pytest.raises(HttpConfigError, match="MNEMO_AUTH_TOKEN"):
            load_http_settings()

    def test_token_whitespace_is_stripped(self, monkeypatch):
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", " abc\n")
        assert load_http_settings().token == "abc"

    def test_defaults(self, monkeypatch):
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", TOKEN)
        assert load_http_settings() == HttpSettings("127.0.0.1", 8765, TOKEN)

    def test_flags_override_env(self, monkeypatch):
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", TOKEN)
        monkeypatch.setenv("MNEMO_HTTP_HOST", "0.0.0.0")
        monkeypatch.setenv("MNEMO_HTTP_PORT", "9000")
        settings = load_http_settings(host="10.0.0.1", port=9100)
        assert settings == HttpSettings("10.0.0.1", 9100, TOKEN)

    def test_env_used_without_flags(self, monkeypatch):
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", TOKEN)
        monkeypatch.setenv("MNEMO_HTTP_HOST", "0.0.0.0")
        monkeypatch.setenv("MNEMO_HTTP_PORT", "9000")
        assert load_http_settings() == HttpSettings("0.0.0.0", 9000, TOKEN)

    @pytest.mark.parametrize("raw", ["abc", "70000", "0"])
    def test_bad_port_env_names_variable(self, monkeypatch, raw):
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", TOKEN)
        monkeypatch.setenv("MNEMO_HTTP_PORT", raw)
        with pytest.raises(HttpConfigError, match="MNEMO_HTTP_PORT"):
            load_http_settings()

    def test_bad_port_flag_raises(self, monkeypatch):
        monkeypatch.setenv("MNEMO_AUTH_TOKEN", TOKEN)
        with pytest.raises(HttpConfigError, match="--port"):
            load_http_settings(port=70000)

    def test_repr_masks_token(self):
        assert TOKEN not in repr(_settings())


class TestHttpAuth:
    def test_request_without_token_is_401(self):
        assert _initialize(_settings(), {}) == 401

    def test_request_with_wrong_token_is_401(self):
        assert _initialize(_settings(), {"Authorization": "Bearer nope"}) == 401

    def test_request_with_token_initializes(self):
        assert _initialize(_settings(), {"Authorization": f"Bearer {TOKEN}"}) == 200

    def test_tailnet_host_accepted_behind_tailscale_serve(self):
        headers = {"Authorization": f"Bearer {TOKEN}", "Host": "box.tailnet.ts.net"}
        assert _initialize(_settings(), headers) == 200

    def test_tailnet_host_without_token_is_401(self):
        assert _initialize(_settings(), {"Host": "box.tailnet.ts.net"}) == 401

    def test_token_never_logged(self, caplog):
        secret = "s3cret-token-value"
        settings = HttpSettings("127.0.0.1", 8765, secret)
        caplog.set_level(logging.DEBUG)
        _initialize(settings, {"Authorization": "Bearer wrong"})
        _initialize(settings, {"Authorization": f"Bearer {secret}"})
        assert secret not in caplog.text


class TestRun:
    def test_run_http_configures_auth_and_transport(self):
        from mnemo.mcp import server
        from mnemo.mcp.http import BearerTokenVerifier

        with (
            patch.object(server.mcp, "run") as mcp_run,
            patch("mnemo.vectors.backend.configure"),
            patch("atexit.register"),
        ):
            server.run(HttpSettings("0.0.0.0", 9000, TOKEN))
        mcp_run.assert_called_once_with(
            transport="http",
            host="0.0.0.0",
            port=9000,
            show_banner=False,
            path="/mcp",
            host_origin_protection=False,
        )
        assert isinstance(server.mcp.auth, BearerTokenVerifier)

    def test_run_without_settings_stays_stdio(self):
        from mnemo.mcp import server

        with (
            patch.object(server.mcp, "run") as mcp_run,
            patch("mnemo.vectors.backend.configure"),
            patch("atexit.register"),
        ):
            server.run()
        mcp_run.assert_called_once_with()
        assert server.mcp.auth is None
