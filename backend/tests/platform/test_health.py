import uuid

from fastapi.testclient import TestClient

from app.main import app


def test_health_live_ready() -> None:
    with TestClient(app, base_url="http://localhost") as client:
        live_response = client.get("/health/live")
        assert live_response.status_code == 200
        assert live_response.json() == {"status": "ok"}
        assert uuid.UUID(live_response.headers["x-trace-id"]).version == 4

        ready_response = client.get("/health/ready")
        assert ready_response.status_code == 200
        ready_payload = ready_response.json()
        assert ready_payload["status"] == "ok"
        assert ready_payload["checks"] == {"app": "ok", "database": "ok"}
