import json

from border_router import protocol as P
from border_router.assembler import Key
from border_router.forwarder import Request
from border_router.storage import Storage

from test_interop_c import run  # noqa: F401  (also builds the C sender)


class FakeForwarder:
    def __init__(self):
        self.requests: list[Request] = []

    def submit(self, req: Request) -> None:
        self.requests.append(req)


def make(tmp_path):
    fwd = FakeForwarder()
    return Storage(tmp_path / "l", fwd), fwd


def test_image_is_forwarded_not_stored(tmp_path):
    st, fwd = make(tmp_path)
    body = b"\xff\xd8" + bytes(range(256)) * 4 + b"\xff\xd9"
    st.handle(Key(1, P.Kind.IMAGE, 0xABCDEF01), body)
    (req,) = fwd.requests
    assert req.path == f"/images/{0xABCDEF01}" and req.body == body
    assert req.content_type == "image/jpeg"
    assert not list(tmp_path.rglob("*.jpg"))


def test_entry_is_forwarded_with_decimal_message_id(tmp_path):
    st, fwd = make(tmp_path)
    st.handle(Key(1, P.Kind.ENTRY, 4294967295), b'{"type":"entry","image_expected":true}')
    (req,) = fwd.requests
    assert req.path == "/entrance/4294967295" and req.body == b""


def test_entry_with_invalid_json_is_still_forwarded(tmp_path):
    st, fwd = make(tmp_path)
    st.handle(Key(1, P.Kind.ENTRY, 9), b"garbage")
    assert [r.path for r in fwd.requests] == ["/entrance/9"]


def test_battery_report_is_forwarded_per_node(tmp_path):
    st, fwd = make(tmp_path)
    st.handle(Key(3, P.Kind.TELEMETRY, 1), json.dumps({
        "type": "battery_error", "status": "error",
        "master": {"percent": 87, "battery_mv": 4012, "adc_mv": 1190},
        "camera": {"error": "no_report"},
    }).encode())
    (req,) = fwd.requests
    assert req.path == "/telemetry" and req.content_type == "application/json"
    assert json.loads(req.body) == {"id": "dev3-master", "battery": 87}


def test_non_battery_telemetry_is_not_forwarded(tmp_path):
    st, fwd = make(tmp_path)
    st.handle(Key(1, P.Kind.TELEMETRY, 2), b'{"type":"other"}')
    assert fwd.requests == []


def test_json_messages_are_appended_as_lines(tmp_path):
    st, _ = make(tmp_path)
    st.handle(Key(1, P.Kind.TELEMETRY, 5),
              b'{"type":"battery","battery_percent":73,"battery_mv":3987,"adc_mv":1234}')
    st.handle(Key(1, P.Kind.ENTRY, 6), b'{"image_message_id":4,"status":"face"}')
    lines = [json.loads(x) for x in (tmp_path / "l" / "telemetry.jsonl").read_text().splitlines()]
    assert [x["kind"] for x in lines] == ["TELEMETRY", "ENTRY"]
    assert lines[0]["payload"]["battery_percent"] == 73 and lines[1]["payload"]["image_message_id"] == 4
    assert lines[0]["device_id"] == 1 and lines[0]["message_id"] == 5


def test_invalid_json_is_kept_not_lost(tmp_path):
    st, _ = make(tmp_path)
    st.handle(Key(1, P.Kind.TELEMETRY, 1), b"not json")
    rec = json.loads((tmp_path / "l" / "telemetry.jsonl").read_text())
    assert rec["payload"]["_invalid_json"] == "not json"


def test_demo_is_not_stored_or_forwarded(tmp_path):
    st, fwd = make(tmp_path)
    st.handle(Key(1, P.Kind.DEMO, 1), b"Hello world")
    assert not list((tmp_path / "l").iterdir()) and fwd.requests == []


def test_60kb_image_from_the_c_sender_over_a_lossy_channel(tmp_path):
    size = 60_000
    rc, stt, got, *_ = run(size, 200, kind=P.Kind.IMAGE, p_loss=0.05, seed=7, sf=7, bw=125)
    assert rc == 0 and len(got) == 1
    kind, body = got[0]
    assert kind is P.Kind.IMAGE and body == bytes((i * 7 + 3) & 0xFF for i in range(size))
    st, fwd = make(tmp_path)
    st.handle(Key(1, kind, 0xCAFE0001), body)
    assert fwd.requests[0].body == body
    assert stt["nacks"] >= 1   # loss really happened and was repaired
