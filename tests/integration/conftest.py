"""集成测试用的本地假服务：真实 HTTP 往返，但不碰外部网络。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class FakeService:
    """按 (method, path) 路由；请求全部记录下来供断言。"""

    def __init__(self):
        self.requests: list[dict] = []
        self.routes: dict[tuple[str, str], object] = {}
        self.base = ""

    def route(self, method: str, path: str, payload, status: int = 200):
        self.routes[(method, path)] = (status, payload)
        return self

    def handle(self, method: str, path: str, func):
        """func(body, headers) -> (status, payload)"""
        self.routes[(method, path)] = func
        return self

    def calls(self, method: str, path: str) -> list[dict]:
        return [req for req in self.requests if req["method"] == method and req["path"] == path]


def _make_handler(service: FakeService):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            try:
                body = json.loads(raw.decode("utf-8")) if raw else None
            except json.JSONDecodeError:
                body = raw.decode("utf-8", errors="replace")
            path, _, query = self.path.partition("?")
            headers = {key.lower(): value for key, value in self.headers.items()}
            service.requests.append({"method": method, "path": path, "query": query,
                                     "headers": headers, "body": body})

            entry = service.routes.get((method, path))
            if entry is None:
                status, payload = 404, {"error": f"no route for {method} {path}"}
            elif callable(entry):
                status, payload = entry(body, headers)
            else:
                status, payload = entry

            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

    return Handler


@pytest.fixture
def fake_service():
    service = FakeService()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(service))
    service.base = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                              daemon=True)
    thread.start()
    try:
        yield service
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
