import json

from border_router import protocol as P
from border_router.assembler import Key
from border_router.storage import Storage

from test_interop_c import run  # noqa: F401  (also builds the C sender)


def test_image_saved_atomically_with_stable_name(tmp_path):
    st = Storage(tmp_path / "img", tmp_path / "log")
    body = b"\xff\xd8" + bytes(range(256)) * 4 + b"\xff\xd9"
    st.handle(Key(1, P.Kind.IMAGE, 0xABCDEF01), body)
    f = tmp_path / "img" / "dev1_abcdef01.jpg"
    assert f.read_bytes() == body
    assert not list((tmp_path / "img").glob("*.part"))


def test_json_messages_are_appended_as_lines(tmp_path):
    st = Storage(tmp_path / "i", tmp_path / "l")
    st.handle(Key(1, P.Kind.TELEMETRY, 5),
              b'{"type":"battery","battery_percent":73,"battery_mv":3987,"adc_mv":1234}')
    st.handle(Key(1, P.Kind.ENTRY, 6), b'{"image_message_id":4,"status":"face"}')
    lines = [json.loads(x) for x in (tmp_path / "l" / "telemetry.jsonl").read_text().splitlines()]
    assert [x["kind"] for x in lines] == ["TELEMETRY", "ENTRY"]
    assert lines[0]["payload"]["battery_percent"] == 73 and lines[1]["payload"]["image_message_id"] == 4
    assert lines[0]["device_id"] == 1 and lines[0]["message_id"] == 5


def test_invalid_json_is_kept_not_lost(tmp_path):
    st = Storage(tmp_path / "i", tmp_path / "l")
    st.handle(Key(1, P.Kind.TELEMETRY, 1), b"not json")
    rec = json.loads((tmp_path / "l" / "telemetry.jsonl").read_text())
    assert rec["payload"]["_invalid_json"] == "not json"


def test_demo_is_not_stored(tmp_path):
    st = Storage(tmp_path / "i", tmp_path / "l")
    st.handle(Key(1, P.Kind.DEMO, 1), b"Hello world")
    assert not list((tmp_path / "i").iterdir()) and not list((tmp_path / "l").iterdir())


def test_60kb_image_from_the_c_sender_over_a_lossy_channel(tmp_path):
    size = 60_000
    rc, stt, got, *_ = run(size, 200, kind=P.Kind.IMAGE, p_loss=0.05, seed=7, sf=7, bw=125)
    assert rc == 0 and len(got) == 1
    kind, body = got[0]
    assert kind is P.Kind.IMAGE and body == bytes((i * 7 + 3) & 0xFF for i in range(size))
    Storage(tmp_path / "i", tmp_path / "l").handle(Key(1, kind, 0xCAFE0001), body)
    assert (tmp_path / "i" / "dev1_cafe0001.jpg").read_bytes() == body
    assert stt["nacks"] >= 1   # loss really happened and was repaired
