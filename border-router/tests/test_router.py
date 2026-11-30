import zlib

from border_router import protocol as P
from border_router.airtime import DutyCycle
from border_router.router import Router

DEV, K = 7, P.Kind.DEMO


def frames(body: bytes, msg=1, frag=200, corrupt=False):
    parts = [body[i:i + frag] for i in range(0, len(body), frag)]
    crc = zlib.crc32(body)
    out = []
    for i, p in enumerate(parts):
        if corrupt and i == 0:
            p = bytes([p[0] ^ 1]) + p[1:]
        out.append(P.data_frame(K, DEV, msg, i, len(parts), len(body), crc, p))
    end = P.end_frame(P.Header(P.Kind.END, DEV, msg, 0, len(parts), len(body), crc), K)
    return out, end


def answer(r: Router, t: float):
    """Advance past quiet period; return decoded feedback frame (or None)."""
    raw = r.next_tx(t)
    return P.decode(raw) if raw else None


def test_single_fragment_ack():
    got = []
    r = Router(on_message=lambda k, b: got.append(b))
    data, end = frames(b"Hello world")
    r.on_receive(data[0], 0.0)
    assert got == [b"Hello world"]                  # forwarded as soon as complete
    assert r.next_tx(5.0) is None                   # DATA alone never triggers feedback
    r.on_receive(end, 10.0)
    assert r.next_tx(10.1) is None                  # quiet period not over
    fb = answer(r, 10.26)
    assert fb.header.kind is P.Kind.ACK and fb.body == bytes([K])


def test_crc_failure_nack_from_zero_then_ack():
    r = Router()
    bad, end = frames(b"Hello world", corrupt=True)
    r.on_receive(bad[0], 0)
    r.on_receive(end, 0.5)
    fb = answer(r, 1.0)
    assert fb.header.kind is P.Kind.NACK and fb.nack_indices == [0]
    good, end = frames(b"Hello world")
    r.on_receive(good[0], 2.0)
    r.on_receive(end, 2.5)
    assert answer(r, 3.0).header.kind is P.Kind.ACK


def test_lost_fragment_nack_lists_only_missing():
    r = Router()
    data, end = frames(bytes(range(256)) * 3, frag=100)   # 768 B -> 8 fragments
    for i, f in enumerate(data):
        if i != 3:
            r.on_receive(f, 0.1 * i)
    r.on_receive(end, 1.0)
    fb = answer(r, 2.0)
    assert fb.nack_indices == [3]
    r.on_receive(data[3], 3.0)
    r.on_receive(end, 3.5)
    assert answer(r, 4.0).header.kind is P.Kind.ACK


def test_all_data_lost_end_still_nacks_from_zero_in_batches_of_32():
    r = Router()
    data, end = frames(bytes(100) * 50, frag=100)        # 50 fragments
    r.on_receive(end, 0)
    fb = answer(r, 1)
    assert fb.nack_indices == list(range(32))
    for f in data[:32]:
        r.on_receive(f, 2)
    r.on_receive(end, 3)
    assert answer(r, 4).nack_indices == list(range(32, 50))


def test_duplicate_end_gets_another_ack_and_duplicate_data_ignored():
    got = []
    r = Router(on_message=lambda k, b: got.append(b))
    data, end = frames(b"x" * 10)
    r.on_receive(data[0], 0)
    r.on_receive(end, 1)
    assert answer(r, 2).header.kind is P.Kind.ACK
    r.on_receive(data[0], 3)      # duplicate DATA
    r.on_receive(end, 4)          # ACK was lost, sender repeats END
    assert answer(r, 5).header.kind is P.Kind.ACK
    assert len(got) == 1


def test_repeated_end_before_answer_is_coalesced():
    r = Router()
    data, end = frames(b"x" * 10)
    r.on_receive(data[0], 0)
    r.on_receive(end, 1)
    r.on_receive(end, 1.1)
    assert answer(r, 2) is not None and answer(r, 2.1) is None


def test_conflicting_metadata_and_fragment_rejected():
    got = []
    r = Router(on_message=lambda k, b: got.append(b))
    a = P.data_frame(K, DEV, 1, 0, 2, 150, 123, b"a" * 100)
    b = P.data_frame(K, DEV, 1, 1, 2, 151, 123, b"b" * 51)      # other total_size
    r.on_receive(a, 0)
    r.on_receive(b, 1)
    assert r.asm.feedback(r.asm.key_of(P.decode(a)))[1].startswith("NACK 1 missing")
    c = P.data_frame(K, DEV, 1, 0, 2, 150, 123, b"z" * 100)     # same idx, other bytes
    r.on_receive(c, 2)
    assert got == []


def test_limits_reject_oversize():
    r = Router()
    f = P.data_frame(K, DEV, 1, 0, 10001, 2_000_000, 0, b"a")
    r.on_receive(f, 0)
    assert not r._pending and not r.asm._records


def test_non_protocol_frame_is_ignored():
    r = Router()
    r.on_receive(b"\x01\x02garbage", 0)
    assert r.next_tx_time() is None


def test_quiet_period_restarts_on_any_frame_and_duty_cycle_delays():
    d = DutyCycle(10)
    r = Router(0.25, d)
    data, end = frames(b"x" * 10, msg=1)
    r.on_receive(data[0], 0)
    r.on_receive(end, 1)
    r.on_receive(frames(b"y", msg=2)[0][0], 1.2)       # someone else still talking
    assert r.next_tx(1.3) is None and r.next_tx(1.46) is not None
    r.on_transmitted(1.46, 0.1)                         # 0.1 s on air -> 0.9 s silent
    data2, end2 = frames(b"x" * 10, msg=3)
    r.on_receive(data2[0], 1.5)
    r.on_receive(end2, 1.6)
    assert r.next_tx(1.9) is None                       # quiet ok, duty not
    assert r.next_tx(2.47) is not None
