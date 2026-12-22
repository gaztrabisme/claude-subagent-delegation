"""v2.1 login lanes (Codex via host proxy, Gemini/agy via token copy). Offline.

Every credential here is an obvious fake built at import time. Nothing reads the owner's
~/.codex or agy login; the codex auth file is written under tmp_path and CODEX_HOME points at it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.p2_isolation.conftest import (  # noqa: F401
    GOOD,
    TAG,
    fake,
    lock_file,
    make_cfg,
    worktree,
)
from tests.p3_driver.conftest import (  # noqa: F401
    exec_log,
    lane_env,
    make_lane_settings,
    proxy,
    read_trace,
    wait,
)
from tests.p4a.conftest import (  # noqa: F401
    SLOT,
    json_responder,
    make_proxy,
    proxies,
    send,
    sse_responder,
    upstream,
)

# A JWT-shaped fake access token and account id. Not real; long enough that a leak scan
# cannot match by accident.
FAKE_ACCESS = "eyJhbGciOiJub25lIn0." + "ZmFrZS1jb2RleC1hY2Nlc3MtdG9rZW4tbm90LXJlYWw" + ".c2ln"
FAKE_ACCESS_2 = "eyJhbGciOiJub25lIn0." + "c2Vjb25kLWZha2UtY29kZXgtdG9rZW4tbm90LXJlYWw" + ".c2ln"
FAKE_ACCOUNT = "acct-fake-" + "7f3e9a1c"
FAKE_REFRESH = "rt_fake_" + "refresh-token-not-real-" + "0" * 16
CODEX_PATH = "/backend-api/codex/responses"
CODEX_BODY = json.dumps({"model": "gpt-x", "input": [], "stream": True}).encode()

# Google OAuth shapes (fake): an access token and an offline refresh token.
FAKE_GOOGLE_ACCESS = "ya29." + "a0Fake" + "x" * 60
FAKE_GOOGLE_REFRESH = "1//0" + "gFakeRefresh" + "Y" * 60


def write_codex_auth(home: Path, access: str = FAKE_ACCESS, account: str = FAKE_ACCOUNT) -> Path:
    """The real auth.json layout (key names from the owner's file; values fake)."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "auth.json"
    path.write_text(json.dumps({
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": "eyJ.fake-id.token",
            "access_token": access,
            "refresh_token": FAKE_REFRESH,
            "account_id": account,
        },
        "last_refresh": "2026-12-19T00:00:00Z",
    }))
    return path


@pytest.fixture
def codex_home(tmp_path_factory, monkeypatch) -> Path:
    # Outside tmp_path, so a leak scan over the run's files does not see the source file.
    home = tmp_path_factory.mktemp("codex-home")
    write_codex_auth(home)
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


def all_text_under(root: Path) -> str:
    """Every readable file under `root`, decoded loosely, for a leak scan."""
    out = []
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            try:
                out.append(path.read_bytes().decode("utf-8", "ignore"))
            except OSError:
                continue
    return "\n".join(out)
