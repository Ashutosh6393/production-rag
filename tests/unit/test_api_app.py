from fastapi.testclient import TestClient

from app.api.app import app


def test_health_route_reports_service_is_running() -> None:
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
