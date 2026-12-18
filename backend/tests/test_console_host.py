from fastapi.testclient import TestClient

from backend.app.core.config import Settings
from backend.app.main import create_app


def test_console_deep_links_preserve_api_auth_and_missing_assets(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("console")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("app")
    monkeypatch.setenv("AGENTWATCH_CONSOLE_DIR", str(tmp_path))
    with TestClient(create_app(Settings(database_url="postgresql+psycopg://localhost/test"))) as client:
        page = client.get("/audit/traces/example")
        assert page.text == "console"
        assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        assert client.get("/assets/app.js").text == "app"
        assert client.get("/assets/missing.js").status_code == 404
        assert client.get("/api/missing").status_code == 404
        assert client.get("/api/v1/session").status_code == 401
