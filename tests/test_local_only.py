import unittest
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.routing import APIRoute
from starlette.datastructures import Headers
from starlette.responses import Response

from aegis import api


def make_request(host="127.0.0.1:8000", client="127.0.0.1", method="GET",
                 origin=None, sec_fetch_site=None, content_type=None):
    headers = {"host": host}
    if origin is not None:
        headers["origin"] = origin
    if sec_fetch_site is not None:
        headers["sec-fetch-site"] = sec_fetch_site
    if content_type is not None:
        headers["content-type"] = content_type
    return SimpleNamespace(
        headers=Headers(headers),
        client=SimpleNamespace(host=client),
        method=method,
    )


class TestLocalOnly(unittest.TestCase):
    def test_loopback_get_allowed(self):
        api._local_only(make_request(), Response())

    def test_non_loopback_client_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            api._local_only(make_request(client="10.0.0.5"), Response())
        self.assertEqual(ctx.exception.status_code, 403)

    def test_bad_host_header_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            api._local_only(make_request(host="evil.example.com"), Response())
        self.assertEqual(ctx.exception.status_code, 403)

    def test_cross_origin_rejected(self):
        with self.assertRaises(HTTPException):
            api._local_only(
                make_request(origin="http://evil.example.com",
                             sec_fetch_site="cross-site"),
                Response(),
            )

    def test_post_requires_json_content_type(self):
        with self.assertRaises(HTTPException) as ctx:
            api._local_only(
                make_request(method="POST", content_type="text/plain"),
                Response(),
            )
        self.assertEqual(ctx.exception.status_code, 415)

    def test_docs_routes_exist_and_are_gated(self):
        paths = {r.path for r in api.app.routes}
        self.assertTrue({"/docs", "/redoc", "/openapi.json"}.issubset(paths))
        for route in api.app.routes:
            if isinstance(route, APIRoute):
                self.assertTrue(
                    any(d.dependency is api._local_only for d in route.dependencies),
                    f"route {route.path} is not gated by LOCAL_ONLY",
                )


if __name__ == "__main__":
    unittest.main()