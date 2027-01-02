"""Shared test fixtures."""

import pytest

# Every var that steers the embedding client or search scoring. Anything
# reading real values here would make results depend on the machine running the suite.
_ISOLATED_ENV = (
    "MNEMO_EMBED_BASE_URL",
    "MNEMO_EMBED_API_KEY",
    "MNEMO_EMBED_MODEL",
    "MNEMO_EMBED_MAX_TOKENS",
    "MNEMO_EMBED_MAX_REQUEST_TOKENS",
    "MNEMO_SEMANTIC_MIN_SCORE",
    # A developer's exported server settings must not steer `serve --http` tests.
    "MNEMO_AUTH_TOKEN",
    "MNEMO_HTTP_HOST",
    "MNEMO_HTTP_PORT",
)


@pytest.fixture(autouse=True)
def _isolate_embedding_env(monkeypatch):
    """Clear embedding config so tests never reach a real endpoint.

    tests/test_search.py builds ~20 real SearchService instances; with
    credentials exported (as any developer working on mnemo will have) their
    hybrid and semantic paths would hit the configured provider and behave
    differently than in CI. Tests that want these set do so themselves, which
    still wins — monkeypatch.setenv in the test body runs after this fixture.
    """
    for name in _ISOLATED_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path_factory, monkeypatch):
    """Keep tests that use the default library out of the developer's real ~/.mnemo."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture
def library(tmp_path):
    """A seeded search library: real SQLite, in-memory vectors."""
    from tests.fixtures.library import Library

    lib = Library(tmp_path)
    yield lib
    lib.close()
