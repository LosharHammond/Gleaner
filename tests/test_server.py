"""The local API refuses other hosts, cross-site requests and requests without the Gleaner header."""

from starlette.testclient import TestClient

from gleaner.library import Library
from gleaner.server import create_app


def client(tmp_path, host="127.0.0.1:7878"):
    return TestClient(create_app(Library(tmp_path)), base_url=f"http://{host}")


def test_local_only(tmp_path):
    with client(tmp_path) as c:
        assert c.get("/api/state").status_code == 200
        assert c.post("/api/detect", json={"url": "https://youtube.com/watch?v=1"}).status_code == 403   # no header
        r = c.post("/api/detect", json={"url": "https://youtube.com/watch?v=1"}, headers={"X-Gleaner": "1"})
        assert r.json()["kind"] == "streaming"
        r = c.post("/api/detect", json={"url": "x"}, headers={"X-Gleaner": "1", "Origin": "https://evil.example"})
        assert r.status_code == 403
    with client(tmp_path, host="evil.example") as c:
        assert c.get("/api/state").status_code == 403


def test_detect_kinds(tmp_path):
    with client(tmp_path) as c:
        post = lambda url: c.post("/api/detect", json={"url": url}, headers={"X-Gleaner": "1"}).json()  # noqa: E731
        assert post("https://en.wikipedia.org/wiki/Gleaning")["kind"] == "wiki"
        assert post("https://archive.org/details/some_film")["identifier"] == "some_film"
        assert post("https://wtr-lab.com/en/novel/1/x")["kind"] == "book"
        assert post("https://files.example/report.pdf")["kind"] == "file"
