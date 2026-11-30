import pytest

from border_router import protocol as P
from border_router.airtime import DutyCycle, Phy, airtime_us


def test_header_is_22_bytes():
    assert P.HEADER_LEN == 22 and P.MAX_BODY == 233


def test_roundtrip_data_and_control():
    body = b"Hello world"
    crc = P.crc32(body)
    raw = P.data_frame(P.Kind.DEMO, 1, 0xDEADBEEF, 0, 1, len(body), crc, body)
    f = P.decode(raw)
    assert f.body == body and f.header.message_id == 0xDEADBEEF and f.header.crc32 == crc
    assert P.decode(P.ack_frame(f.header, P.Kind.DEMO)).header.kind is P.Kind.ACK
    like = P.Header(P.Kind.END, 1, 2, 0, 10, 2000, 0)
    n = P.decode(P.nack_frame(like, P.Kind.DEMO, [0, 5, 9]))
    assert n.nack_indices == [0, 5, 9] and n.data_kind is P.Kind.DEMO


def test_wire_vector():
    # hand-computed: BS v1 DEMO dev 1 msg 2 idx 0 count 1 size 3 crc of b"abc"
    raw = P.data_frame(P.Kind.DEMO, 1, 2, 0, 1, 3, P.crc32(b"abc"), b"abc")
    assert raw.hex() == "42530107" "0001" "00000002" "0000" "0001" "00000003" "352441c2" "616263"


@pytest.mark.parametrize("raw", [
    b"", b"BS", b"XX" + bytes(30),
    bytes([0x42, 0x53, 9, 7]) + bytes(30),                       # bad version
])
def test_bad_frames(raw):
    with pytest.raises(P.ProtocolError):
        P.decode(raw)


def test_nack_must_be_ascending_and_in_range():
    like = P.Header(P.Kind.END, 1, 1, 0, 4, 100, 0)
    good = P.nack_frame(like, P.Kind.DEMO, [1, 2])
    P.decode(good)
    bad = bytearray(good)
    bad[-4:] = bytes([0, 2, 0, 1])
    with pytest.raises(P.ProtocolError):
        P.decode(bytes(bad))
    with pytest.raises(P.ProtocolError):
        P.decode(P.nack_frame(like, P.Kind.DEMO, [4]))


def test_airtime_reference_values():
    # SF7/125k/CR4-5/8 preamble, 10 B payload with CRC: 41.216 ms (Semtech calculator)
    assert airtime_us(Phy(7, 125, 1, 8), 10) == 41216
    assert Phy(12, 125).low_data_rate_optimize and not Phy(10, 125).low_data_rate_optimize
    assert airtime_us(Phy(9, 125, 1, 8), 255) > airtime_us(Phy(9, 125, 1, 8), 23)


def test_duty_cycle():
    d = DutyCycle(10)
    d.record(100.0, 1.0)
    assert d.ready_at() == pytest.approx(110.0)  # 1 s on air + 9 s off
