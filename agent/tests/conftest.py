import pytest


@pytest.fixture(autouse=True)
def _isolated_state_dir(tmp_path_factory, monkeypatch):
    """Self-update / rollback markers must never touch the real agent state dir."""
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path_factory.mktemp("state")))


@pytest.fixture(autouse=True)
def _no_trusted_keys_by_default(monkeypatch):
    """The shipped update_keys.TRUSTED_KEYS holds the production key; tests that exercise signing set their own
    (monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [...])), everything else runs in transition mode."""
    from pfh_agent import update_keys
    monkeypatch.setattr(update_keys, "TRUSTED_KEYS", [])
