import json

import pytest
from sqlalchemy import text

from backend.app.core.config import Settings
from scripts import demo_analytics, seed


@pytest.mark.parametrize("module", [seed, demo_analytics])
def test_seed_saves_credentials_without_printing_or_reissuing(database, tmp_path, monkeypatch, capsys, module):
    url, _ = database
    destination = tmp_path / "tokens.json"
    monkeypatch.setattr(module, "Settings", lambda: Settings(database_url=url, app_env="development"))
    monkeypatch.setattr("sys.argv", ["seed", "--token-file", str(destination)])
    module.main()
    tokens = json.loads(destination.read_text())
    assert tokens
    if module is seed:
        assert "payment-agent-01" in tokens and "payment-bank-verifier" in tokens
    output = capsys.readouterr().out
    assert all(value not in output for value in tokens.values())
    previous = destination.read_bytes()
    module.main()
    assert destination.read_bytes() == previous


def test_seed_existing_token_file_rolls_back_instead_of_losing_credentials(database, tmp_path, monkeypatch):
    url, sessions = database
    destination = tmp_path / "tokens.json"
    destination.write_text("existing private file")
    monkeypatch.setattr(seed, "Settings", lambda: Settings(database_url=url, app_env="development"))
    monkeypatch.setattr("sys.argv", ["seed", "--token-file", str(destination)])
    with pytest.raises(FileExistsError):
        seed.main()
    assert destination.read_text() == "existing private file"
    with sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM tenants")) == 0
