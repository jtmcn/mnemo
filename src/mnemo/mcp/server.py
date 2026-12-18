"""FastMCP server for mnemo book search.

IMPORTANT: Never use print() - corrupts STDIO transport.
Use logging to stderr only.
"""

import atexit
import importlib
import logging
import math
import os
import sys
from typing import TYPE_CHECKING

from fastmcp import FastMCP

from mnemo import __version__

if TYPE_CHECKING:
    from mnemo.mcp.http import HttpSettings

# Configure logging to stderr (critical for STDIO)
_level_name = os.environ.get("MNEMO_LOG_LEVEL", "INFO").upper()
_log_level = getattr(logging, _level_name, logging.INFO)
logging.basicConfig(
    level=_log_level,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger(__name__)

mcp = FastMCP(f"mnemo v{__version__}")

# Import domain tool modules to trigger @mcp.tool registration
import mnemo.mcp.tools_books  # noqa: F401, E402
import mnemo.mcp.tools_metadata  # noqa: F401, E402
import mnemo.mcp.tools_search  # noqa: F401, E402
import mnemo.mcp.tools_summaries  # noqa: F401, E402

importlib.import_module("mnemo.mcp.tools_figures")

DEFAULT_VECTOR_IDLE_SECONDS = 300.0
# threading.Timer overflows beyond TIMEOUT_MAX; a year already means "never unload".
MAX_VECTOR_IDLE_SECONDS = 365 * 24 * 3600.0


def vector_idle_seconds() -> float:
    """MNEMO_VECTOR_IDLE_SECONDS: idle time before the vector worker stops; 0 disables."""
    raw = os.environ.get("MNEMO_VECTOR_IDLE_SECONDS")
    if raw is None or not raw.strip():
        return DEFAULT_VECTOR_IDLE_SECONDS
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not value >= 0.0 or math.isinf(value):
        logger.warning(
            "MNEMO_VECTOR_IDLE_SECONDS=%r is not a non-negative number; using %s",
            raw,
            DEFAULT_VECTOR_IDLE_SECONDS,
        )
        return DEFAULT_VECTOR_IDLE_SECONDS
    return min(value, MAX_VECTOR_IDLE_SECONDS)


def run(http_settings: "HttpSettings | None" = None) -> None:
    """Serve over STDIO, or HTTP when given settings, with Chroma in an idle-stopping worker."""
    from mnemo.vectors import backend

    idle = vector_idle_seconds()
    if idle > 0:
        backend.configure("worker", idle)
    else:
        backend.configure("shared")
    # atexit only: cached store handles are dead after shutdown().
    atexit.register(backend.shutdown)
    if http_settings is None:
        mcp.run()  # STDIO transport
        return

    from mnemo.mcp.http import MCP_PATH, configure_auth, http_kwargs

    configure_auth(mcp, http_settings)
    host, port = http_settings.host, http_settings.port
    logger.info("Serving MCP over HTTP on %s:%s%s", host, port, MCP_PATH)
    mcp.run(transport="http", host=host, port=port, show_banner=False, **http_kwargs())


if __name__ == "__main__":
    run()
