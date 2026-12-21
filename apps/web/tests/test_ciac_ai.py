from fastapi.testclient import TestClient
from rev_babel_web.main import app

client = TestClient(app)


def test_ciac_ai_landing_page_is_served():
    r = client.get("/ciac-ai/")
    assert r.status_code == 200
    assert "Capire gli LLM e gli Agenti" in r.text


def test_ciac_ai_without_slash_redirects():
    r = client.get("/ciac-ai", follow_redirects=False)
    assert r.status_code in (301, 307)
    assert r.headers["location"].endswith("/ciac-ai/")


def test_ciac_ai_2_is_served_with_relative_redirect():
    r = client.get("/ciac-ai-2", follow_redirects=False)
    assert r.headers["location"] == "/ciac-ai-2/"
    assert client.get("/ciac-ai-2/").status_code == 200
