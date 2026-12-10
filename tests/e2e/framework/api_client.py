"""Lightweight reusable HTTP/JSON API client for E2E test setup, polling, and assertions."""
import json
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class ApiClient:
    """Standard-library HTTP client usable across any REST/JSON service under test."""

    def __init__(self, base_url: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self._opener = urllib.request.build_opener(NoRedirect)

    def request(
        self,
        path: str,
        method: str = 'GET',
        body: dict | list | None = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], dict | list | bytes | None]:
        req_headers = {'Content-Type': 'application/json'}
        if token:
            req_headers['Authorization'] = f'Bearer {token}'
        if headers:
            req_headers.update(headers)

        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f'{self.base_url}{path}',
            data=data,
            method=method.upper(),
            headers=req_headers,
        )
        try:
            resp = self._opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            resp = exc

        with resp:
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            ctype = resp.headers.get_content_type()
            parsed = json.loads(raw) if raw and ctype == 'application/json' else raw
            return resp.status, resp_headers, parsed

    def get(self, path: str, **kwargs):
        return self.request(path, method='GET', **kwargs)

    def post(self, path: str, body=None, **kwargs):
        return self.request(path, method='POST', body=body, **kwargs)

    def put(self, path: str, body=None, **kwargs):
        return self.request(path, method='PUT', body=body, **kwargs)

    def delete(self, path: str, **kwargs):
        return self.request(path, method='DELETE', **kwargs)

    @staticmethod
    def poll_until(predicate, timeout_s: float = 10.0, interval_s: float = 0.35, description: str = 'condition'):
        deadline = time.monotonic() + timeout_s
        last_val = None
        while time.monotonic() < deadline:
            last_val = predicate()
            if last_val:
                return last_val
            time.sleep(interval_s)
        raise AssertionError(f'Timed out after {timeout_s}s waiting for {description}; last value={last_val!r}')


class PlaywrightApi:
    """Reusable wrapper around Playwright's native APIRequestContext."""

    def __init__(self, request_context):
        self.context = request_context

    def request(
        self,
        path: str,
        method: str = 'GET',
        body: dict | list | None = None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], dict | list | bytes | None]:
        req_headers = {'Content-Type': 'application/json'}
        if token:
            req_headers['Authorization'] = f'Bearer {token}'
        if headers:
            req_headers.update(headers)

        kwargs = {'headers': req_headers}
        if body is not None:
            kwargs['data'] = body
        if params is not None:
            kwargs['params'] = params

        resp = self.context.fetch(path, method=method.upper(), **kwargs)
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        raw = resp.body()
        ctype = resp_headers.get('content-type', '')
        parsed = json.loads(raw) if raw and 'application/json' in ctype else raw
        return resp.status, resp_headers, parsed

    def get(self, path: str, **kwargs):
        return self.request(path, method='GET', **kwargs)

    def post(self, path: str, body=None, **kwargs):
        return self.request(path, method='POST', body=body, **kwargs)

    def put(self, path: str, body=None, **kwargs):
        return self.request(path, method='PUT', body=body, **kwargs)

    def delete(self, path: str, **kwargs):
        return self.request(path, method='DELETE', **kwargs)

    def poll_until(self, predicate, timeout_s: float = 10.0, interval_s: float = 0.35, description: str = 'condition'):
        return ApiClient.poll_until(predicate, timeout_s=timeout_s, interval_s=interval_s, description=description)

    def dispose(self) -> None:
        self.context.dispose()
