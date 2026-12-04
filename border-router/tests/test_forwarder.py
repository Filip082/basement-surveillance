import http.server
import threading
import time

from border_router.forwarder import Forwarder, PermanentError, Request


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def fast(send, **kw):
    f = Forwarder("http://backend:8000/", send=send, backoff_min_s=0.01, backoff_max_s=0.02, **kw)
    f.start()
    return f


def test_requests_are_sent_in_order_to_base_url():
    seen = []
    f = fast(lambda url, req, t: seen.append(url) or 200)
    f.submit(Request("/entrance/1"))
    f.submit(Request("/images/1", b"jpg", "image/jpeg"))
    assert wait_for(lambda: len(seen) == 2)
    f.stop()
    assert seen == ["http://backend:8000/entrance/1", "http://backend:8000/images/1"]
    assert f.sent == 2 and f.dropped == 0


def test_network_errors_are_retried_until_success():
    calls = []

    def send(url, req, t):
        calls.append(url)
        if len(calls) < 3:
            raise OSError("connection refused")
        return 201

    f = fast(send)
    f.submit(Request("/entrance/7"))
    assert wait_for(lambda: f.sent == 1)
    f.stop()
    assert len(calls) == 3


def test_permanent_rejection_is_dropped_and_queue_continues():
    seen = []

    def send(url, req, t):
        seen.append(req.path)
        if req.path == "/bad":
            raise PermanentError("HTTP 400")
        return 200

    f = fast(send)
    f.submit(Request("/bad"))
    f.submit(Request("/good"))
    assert wait_for(lambda: f.sent == 1)
    f.stop()
    assert seen == ["/bad", "/good"] and f.dropped == 1


def test_full_queue_drops_new_requests():
    f = Forwarder("http://x", send=lambda *a: 200, max_queue=1)   # not started
    f.submit(Request("/a"))
    f.submit(Request("/b"))
    assert f.pending == 1 and f.dropped == 1


def test_real_http_post_against_local_server():
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers["Content-Length"])
            got.update(path=self.path, ctype=self.headers.get("Content-Type"), body=self.rfile.read(n))
            code = 400 if self.path == "/reject" else 201
            self.send_response(code)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    f = Forwarder(f"http://127.0.0.1:{srv.server_port}")
    f.start()
    try:
        f.submit(Request("/images/42", b"\xff\xd8\xff\xd9", "image/jpeg"))
        assert wait_for(lambda: f.sent == 1)
        assert got == {"path": "/images/42", "ctype": "image/jpeg", "body": b"\xff\xd8\xff\xd9"}
        f.submit(Request("/reject"))
        assert wait_for(lambda: f.dropped == 1)
    finally:
        f.stop()
        srv.shutdown()
