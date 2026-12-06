"""Security & permission boundary tests for Web Admin auth, settings redaction, rate limits, and avatar upload."""

from __future__ import annotations

from fastapi.testclient import TestClient

from bot_core.web_admin.app import create_app
from tests.conftest import make_test_png


def test_quick_debug_login_blocked_for_lan_and_proxied_clients(isolated_runtime):
    """LAN guests and proxied requests must NOT bypass admin password via quick_debug=True."""
    rt = isolated_runtime
    app = create_app(rt.project_root, runtime=rt)

    # Direct LAN client
    with TestClient(app, client=("192.168.1.88", 54321)) as lan_client:
        st = lan_client.get("/api/auth/status").json()
        assert st["is_admin"] is False
        assert st["allow_debug_quick_admin"] is False

        resp = lan_client.post("/api/auth/login", json={"quick_debug": True})
        assert resp.status_code == 403

        # Wrong password still 401; real password still works
        assert lan_client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
        ok = lan_client.post(
            "/api/auth/login",
            json={"password": rt.config_mgr.config.web_admin.admin_password},
        )
        assert ok.status_code == 200
        assert lan_client.get("/api/auth/status").json()["is_admin"] is True


def test_quick_debug_login_blocked_for_proxied_loopback(isolated_runtime):
    """Reverse-proxied request claiming loopback peer with X-Forwarded-For must stay guest."""
    rt = isolated_runtime
    app = create_app(rt.project_root, runtime=rt)
    with TestClient(app, client=("127.0.0.1", 54322)) as proxied_client:
        headers = {"X-Forwarded-For": "192.168.1.99"}
        st = proxied_client.get("/api/auth/status", headers=headers).json()
        assert st["is_admin"] is False
        assert st["allow_debug_quick_admin"] is False
        assert proxied_client.post("/api/auth/login", json={"quick_debug": True}, headers=headers).status_code == 403


def test_settings_password_redacted_and_preserved_on_put(isolated_runtime):
    """GET/PUT/reload/restore must never leak admin_password, and blank password in PUT preserves existing password."""
    rt = isolated_runtime
    rt.config_mgr.update({"web_admin": {"admin_password": "super-secret-pass"}}, backup=False)
    app = create_app(rt.project_root, runtime=rt)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        got = client.get("/api/settings")
        assert got.status_code == 200
        cfg = got.json()["config"]
        assert cfg["web_admin"]["admin_password"] == ""

        # Round-trip the redacted config back to PUT /api/settings
        put_resp = client.put("/api/settings", json={"config": cfg})
        assert put_resp.status_code == 200
        assert put_resp.json()["config"]["web_admin"]["admin_password"] == ""
        # Stored password must remain intact
        assert rt.config_mgr.config.web_admin.admin_password == "super-secret-pass"

        reload_resp = client.post("/api/settings/reload")
        assert reload_resp.status_code == 200
        assert reload_resp.json()["config"]["web_admin"]["admin_password"] == ""


def test_guest_heavy_endpoints_protected(isolated_runtime):
    """Guests cannot call batch meme ZIP; single meme render and collection ZIP enforce per-IP rate limits."""
    rt = isolated_runtime
    coll = rt.collection_service.create_collection(name="album_rl", kind="custom")
    app = create_app(rt.project_root, runtime=rt)

    with TestClient(app, client=("192.168.1.77", 51000)) as guest:
        # Batch meme endpoints require admin
        assert guest.get("/api/memes/batch/a2ui").status_code == 403
        assert guest.post("/api/memes/batch/download", data={"account": "u001"}).status_code == 403

        # Guest collection ZIP download rate-limited after 5/min
        for _ in range(5):
            assert guest.get(f"/api/collections/{coll.id}/download").status_code == 200
        assert guest.get(f"/api/collections/{coll.id}/download").status_code == 429

        # Guest single meme render rate-limited after 10/min
        for _ in range(10):
            r = guest.post("/api/memes/petpet/render", json={"accounts": ["u001"], "texts": [], "options": {}})
            assert r.status_code == 200
        assert guest.post("/api/memes/petpet/render", json={"accounts": ["u001"], "texts": [], "options": {}}).status_code == 429


def test_avatar_upload_blocks_path_traversal(isolated_runtime):
    """Avatar upload must reject path traversal account names."""
    rt = isolated_runtime
    app = create_app(rt.project_root, runtime=rt)
    png = make_test_png(64, 64, seed=1)

    with TestClient(app, client=("127.0.0.1", 50000)) as admin:
        for bad_acct in ("../evil", "..\\evil", "a/b", "a\\b", "..", "."):
            resp = admin.post(
                "/api/settings/avatars",
                data={"account": bad_acct, "target": "avatars"},
                files={"file": ("x.png", png, "image/png")},
            )
            assert resp.status_code == 400, f"Expected 400 for {bad_acct!r}, got {resp.status_code}"
