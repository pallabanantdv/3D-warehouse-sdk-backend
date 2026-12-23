from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_routes():
    for path in ("/health", "/api/v1/health"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


def test_openapi_exposes_both_health_routes():
    paths = client.get("/openapi.json").json()["paths"]
    assert "/health" in paths and "/api/v1/health" in paths


def test_cors_preflight():
    response = client.options("/api/v1/health", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
