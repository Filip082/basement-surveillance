import json

from border_router import protocol as P
from border_router.assembler import Key
from border_router.events import EventLinker
from border_router.storage import Storage

JPEG = b"\xff\xd8" + bytes(range(100)) + b"\xff\xd9"
ENTRY = b'{"type":"entry","message_id":3405691582,"image_expected":true}'


def records(tmp_path):
    f = tmp_path / "l" / "events.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def make(tmp_path, timeout=100.0):
    clk = Clock()
    return Storage(tmp_path / "i", tmp_path / "l", link_timeout_s=timeout, clock=clk), clk


def test_entry_then_image_are_linked_by_message_id(tmp_path):
    st, clk = make(tmp_path)
    st.handle(Key(1, P.Kind.ENTRY, 0xCAFEBABE), ENTRY)
    assert records(tmp_path) == []          # still waiting for the picture
    clk.t = 500
    st.handle(Key(1, P.Kind.IMAGE, 0xCAFEBABE), JPEG)
    (rec,) = records(tmp_path)
    assert rec["status"] == "complete" and rec["message_id"] == 0xCAFEBABE
    assert rec["image_file"] == "dev1_cafebabe.jpg" and rec["entry"]["image_expected"] is True
    assert (tmp_path / "i" / rec["image_file"]).read_bytes() == JPEG


def test_image_before_entry_is_still_linked(tmp_path):
    st, _ = make(tmp_path)
    st.handle(Key(1, P.Kind.IMAGE, 7), JPEG)
    assert records(tmp_path) == []
    st.handle(Key(1, P.Kind.ENTRY, 7), b'{"type":"entry","image_expected":true}')
    assert records(tmp_path)[0]["status"] == "complete"


def test_different_ids_or_devices_are_not_mixed(tmp_path):
    st, _ = make(tmp_path)
    st.handle(Key(1, P.Kind.ENTRY, 10), ENTRY)
    st.handle(Key(2, P.Kind.IMAGE, 10), JPEG)      # same id, other device
    st.handle(Key(1, P.Kind.IMAGE, 11), JPEG)      # same device, other id
    assert records(tmp_path) == [] and st.linker.pending == 3


def test_entry_without_image_closes_after_timeout(tmp_path):
    st, clk = make(tmp_path, timeout=100)
    st.handle(Key(1, P.Kind.ENTRY, 5), ENTRY)
    clk.t = 99
    st.poll()
    assert records(tmp_path) == []
    clk.t = 101
    st.poll()
    (rec,) = records(tmp_path)
    assert rec["status"] == "entry_only" and rec["image_file"] is None
    st.poll()
    assert len(records(tmp_path)) == 1             # written once only


def test_entry_that_announces_no_image_is_closed_immediately(tmp_path):
    st, _ = make(tmp_path)
    st.handle(Key(1, P.Kind.ENTRY, 5), b'{"type":"entry","image_expected":false}')
    assert records(tmp_path)[0]["status"] == "entry_only"


def test_image_without_entry_closes_after_timeout(tmp_path):
    st, clk = make(tmp_path, timeout=10)
    st.handle(Key(1, P.Kind.IMAGE, 9), JPEG)
    clk.t = 11
    st.poll()
    assert records(tmp_path)[0]["status"] == "image_only"


def test_duplicate_entry_after_completion_is_ignored(tmp_path):
    st, _ = make(tmp_path)
    st.handle(Key(1, P.Kind.ENTRY, 1), ENTRY)
    st.handle(Key(1, P.Kind.IMAGE, 1), JPEG)
    st.handle(Key(1, P.Kind.ENTRY, 1), ENTRY)
    assert len(records(tmp_path)) == 1 and st.linker.pending == 0


def test_on_event_callback(tmp_path):
    got = []
    lk = EventLinker(tmp_path, on_event=got.append)
    lk.on_entry(1, 2, {"image_expected": True}, 0)
    lk.on_image(1, 2, "dev1_00000002.jpg", 1)
    assert got[0]["status"] == "complete"


def test_battery_report_warnings(tmp_path, caplog):
    st, _ = make(tmp_path)
    ok = {"type": "battery", "status": "ok", "master": {"percent": 80, "battery_mv": 4000, "adc_mv": 1200},
          "camera": {"percent": 12, "battery_mv": 3500, "adc_mv": 900}}
    bad = {"type": "battery_error", "status": "error", "master": {"percent": 80, "battery_mv": 4000, "adc_mv": 1200},
           "camera": {"error": "no report from the camera node"}}
    with caplog.at_level("INFO"):
        st.handle(Key(1, P.Kind.TELEMETRY, 1), json.dumps(ok).encode())
        st.handle(Key(1, P.Kind.TELEMETRY, 2), json.dumps(bad).encode())
    text = caplog.text
    assert "camera: 12 %" in text and "LOW" in text
    assert "camera: reading problem (no report from the camera node)" in text
    lines = (tmp_path / "l" / "telemetry.jsonl").read_text().splitlines()
    assert len(lines) == 2          # raw records are still stored
