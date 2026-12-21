from fastapi.testclient import TestClient
from rev_babel_web.main import app

client = TestClient(app)


def test_satc_ai_landing_page_is_served():
    r = client.get("/satc-ai/")
    assert r.status_code == 200
    assert "Capire gli LLM e gli Agenti" in r.text
    assert "Sex &amp; the City" in r.text


def test_satc_ai_without_slash_redirects():
    r = client.get("/satc-ai", follow_redirects=False)
    assert r.status_code in (301, 307)
    assert r.headers["location"] == "/satc-ai/"


def test_satc_ai_2_is_served_with_relative_redirect():
    r = client.get("/satc-ai-2", follow_redirects=False)
    assert r.status_code in (301, 307)
    assert r.headers["location"] == "/satc-ai-2/"
    r2 = client.get("/satc-ai-2/")
    assert r2.status_code == 200
    assert "Sex &amp; the City" in r2.text
