"""W10 production response and security regressions."""

from pathlib import Path

from fastapi.testclient import TestClient

from paperflow.api.app import create_app


def assert_protected(response, *, cache: str = "no-store") -> None:
    policy = response.headers["content-security-policy"]
    for directive in (
        "default-src 'none'", "script-src 'self'", "style-src 'self'", "connect-src 'self'",
        "base-uri 'none'", "frame-ancestors 'none'", "form-action 'self'",
    ):
        assert directive in policy
    assert "'unsafe-inline'" not in policy and "'unsafe-eval'" not in policy
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == cache
    assert "access-control-allow-origin" not in response.headers


def test_spa_and_api_fallback_have_distinct_responses(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    shell = '<html><script type="module" src="/assets/test.js"></script></html>'
    (dist / "index.html").write_text(shell, encoding="utf-8")
    (assets / "test.js").write_text("export {};", encoding="utf-8")
    app = create_app(tmp_path, dist_dir=dist)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        for path in ("/", "/index.html", "/slots/slot.v2", "/assets/", "/submission"):
            page = client.get(path)
            assert page.status_code == 200 and page.text == shell
            assert_protected(page)
        head = client.head("/slots/slot.v2")
        assert head.status_code == 200 and not head.content
        assert_protected(head)
        asset = client.get("/assets/test.js")
        assert asset.status_code == 200 and "javascript" in asset.headers["content-type"]
        assert_protected(asset, cache="no-cache")
        for method, path in (
            ("GET", "/api/missing"), ("POST", "/api/missing"), ("GET", "/assets/missing.js"),
        ):
            error = client.request(method, path)
            assert error.status_code == 404 and error.json()["error_code"] == "ERR_NOT_FOUND"
            assert_protected(error)
        known = client.post("/api/health")
        assert known.status_code == 405 and "GET" in known.headers["allow"]
        assert_protected(known)


def test_headers_apply_to_early_rejections_and_unexpected_errors(tmp_path: Path) -> None:
    app = create_app(tmp_path, dist_dir=tmp_path / "missing-build")

    @app.get("/api/test-failure")
    def failure() -> None:
        raise RuntimeError("private diagnostic")

    with TestClient(
        app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False,
    ) as client:
        hint = client.get("/")
        assert hint.status_code == 200 and "npm run build" in hint.text
        assert "style=" not in hint.text
        assert_protected(hint)
        for headers, code in (
            ({"Origin": "http://127.0.0.1:8766"}, "ERR_ORIGIN_FORBIDDEN"),
            ({"Host": "paperflow.example:8765"}, "ERR_HOST_FORBIDDEN"),
        ):
            for method, path in (("GET", "/"), ("OPTIONS", "/api/health")):
                error = client.request(method, path, headers=headers)
                assert error.status_code == 403 and error.json()["error_code"] == code
                assert_protected(error)
        matched = client.get("/api/health", headers={"Origin": "http://127.0.0.1:8765"})
        assert matched.status_code == 200
        assert_protected(matched)
        error = client.get("/api/test-failure")
        assert error.status_code == 500 and error.json()["error_code"] == "ERR_INTERNAL"
        assert "private diagnostic" not in error.text
        assert_protected(error)
