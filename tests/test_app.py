from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_index_page():
    response = client.get("/")
    assert response.status_code == 200
    assert "Morning Blick" in response.text


def test_ask_echoes_the_question():
    response = client.post("/ask", data={"question": "What first?"})
    assert response.json() == {"question": "What first?", "answer": "You asked: What first?"}


def test_ask_with_invalid_utf8_is_not_a_500():
    response = client.post(
        "/ask", content=b"question=caf%E9+\xff", headers={"content-type": "application/x-www-form-urlencoded"}
    )
    assert response.status_code == 200
    assert response.json()["question"].startswith("caf")
