from fastapi.testclient import TestClient

from main import app

client = TestClient(app)


def test_create_and_redirect():
    resp = client.post("/shorten", json={"original_url": "https://example.com"})
    assert resp.status_code == 201
    data = resp.json()
    assert "short_code" in data

    redirect_resp = client.get(f"/{data['short_code']}", follow_redirects=False)
    assert redirect_resp.status_code in (302, 307)
    assert redirect_resp.headers["location"].rstrip("/") == "https://example.com"


def test_not_found():
    resp = client.get("/nonexistent")
    assert resp.status_code == 404
    assert resp.json()["error"] == "LINK_NOT_FOUND"


def test_admin_forbidden():
    resp = client.get("/admin/links")
    assert resp.status_code == 403


def test_request_id_header():
    resp = client.get("/nonexistent")
    assert "X-Request-ID" in resp.headers