from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass
from email.message import Message
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


GITHUB_HOST = "api.github.com"
MAX_RESPONSE_BYTES = 2_000_000


class GitHubClientError(RuntimeError):
    pass


class GitHubRateLimited(GitHubClientError):
    pass


class GitHubNotFound(GitHubClientError):
    pass


class GitHubTimeout(GitHubClientError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass(frozen=True)
class GitHubResponse:
    status: int
    data: Any
    headers: dict[str, str]


class GitHubClient:
    def __init__(self, token_env: str = "GITHUB_TOKEN", timeout_s: int = 15) -> None:
        self.token_env = token_env
        self.timeout_s = timeout_s

    def _request(self, path: str, etag: str | None = None,
                 last_modified: str | None = None) -> GitHubResponse:
        if not path.startswith("/") or "://" in path:
            raise GitHubClientError("Invalid GitHub API path")
        url = "https://" + GITHUB_HOST + path
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "AEGIS-Monitor",
        }
        token = os.getenv(self.token_env)
        if token:
            headers["Authorization"] = "Bearer " + token
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        request = Request(url, headers=headers, method="GET")
        opener = build_opener(ProxyHandler({}), _NoRedirect)
        try:
            with opener.open(request, timeout=self.timeout_s) as response:
                status = response.status
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                response_headers = {k.lower(): v for k, v in response.headers.items()}
        except HTTPError as exc:
            status = exc.code
            raw = exc.read(MAX_RESPONSE_BYTES + 1)
            response_headers = {k.lower(): v for k, v in exc.headers.items()}
        except (TimeoutError, socket.timeout):
            raise GitHubTimeout("GitHub request timed out")
        except URLError as exc:
            raise GitHubClientError("GitHub transport error") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise GitHubClientError("GitHub response exceeds bound")
        if status == 304:
            return GitHubResponse(status, None, response_headers)
        if status == 403 or status == 429:
            raise GitHubRateLimited(response_headers.get("retry-after", ""))
        if status == 404:
            raise GitHubNotFound("Repository not found or inaccessible")
        if status >= 500:
            raise GitHubClientError(f"GitHub transient error {status}")
        if status < 200 or status >= 300:
            raise GitHubClientError(f"GitHub response status {status}")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GitHubClientError("Invalid GitHub JSON") from exc
        if not isinstance(data, list):
            raise GitHubClientError("Expected GitHub JSON list")
        return GitHubResponse(status, data, response_headers)

    def issues(self, owner: str, repo: str, etag: str | None = None,
               last_modified: str | None = None) -> GitHubResponse:
        path = f"/repos/{owner}/{repo}/issues?state=all&sort=created&direction=desc&per_page=20"
        return self._request(path, etag, last_modified)

    def releases(self, owner: str, repo: str, etag: str | None = None,
                 last_modified: str | None = None) -> GitHubResponse:
        path = f"/repos/{owner}/{repo}/releases?per_page=20"
        return self._request(path, etag, last_modified)
