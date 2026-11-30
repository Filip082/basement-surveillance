"""The REAL C sender (master-node/src/lora/*.c, host build) against the REAL Python
router, over a simulated lossy channel with a virtual clock."""
import pathlib
import random
import shutil
import subprocess

import pytest

from border_router import protocol as P
from border_router.airtime import DutyCycle, Phy, airtime_us
from border_router.router import Router

HOST = pathlib.Path(__file__).resolve().parents[2] / "master-node" / "test" / "host"
EXE = HOST / "sim_sender"


@pytest.fixture(scope="module", autouse=True)
def build():
    if not shutil.which("cc"):
        pytest.skip("no C compiler")
    subprocess.run(["make", "-C", str(HOST)], check=True, capture_output=True)


def run(size, frag, *, kind=P.Kind.DEMO, corrupt=0, up_drop=(), down_drop=(), p_loss=0.0,
        seed=1, sf=9, bw=125, msg=0xCAFE0001, duty=None):
    phy = Phy(sf, bw, 1, 8)
    got = []
    router = Router(0.25, DutyCycle(duty) if duty else None, on_message=lambda k, b: got.append((k.kind, b)))
    proc = subprocess.Popen([str(EXE), str(int(kind)), "1", str(msg), str(size), str(frag),
                             str(corrupt), str(sf), str(bw)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    rng = random.Random(seed)
    up = down = 0
    prev_end = None
    log = []
    while True:
        line = proc.stdout.readline().split()
        if not line:
            raise AssertionError("C sender died: " + proc.stderr.read())
        if line[0] == "RESULT":
            proc.wait(timeout=5)
            return int(line[1]), dict(zip(("data", "end", "nacks", "end_to", "air"), map(int, line[2:]))), \
                got, router, proc.stderr.read(), log
        t = int(line[1])
        if line[0] == "TX":
            raw = bytes.fromhex(line[2])
            if prev_end is not None:
                assert t == prev_end, "C and Python airtime disagree"   # same formula
            prev_end = t + airtime_us(phy, len(raw))
            lost = up in up_drop or rng.random() < p_loss
            log.append(("up", up, "LOST" if lost else "ok", P.decode(raw).header.kind.name))
            up += 1
            if not lost:
                router.on_receive(raw, prev_end / 1e6)
            continue
        # RX window
        timeout_us = int(line[2]) * 1000
        window_end = t + timeout_us
        reply = "TIMEOUT"
        nxt = router.next_tx_time()
        if nxt is not None and nxt * 1e6 <= window_end:
            start = max(nxt * 1e6, t)
            raw = router.next_tx(start / 1e6)
            air = airtime_us(phy, len(raw))
            router.on_transmitted(start / 1e6, air / 1e6)
            arrive = start + air
            lost = down in down_drop or rng.random() < p_loss
            log.append(("down", down, "LOST" if lost else "ok", P.decode(raw).header.kind.name))
            down += 1
            if arrive <= window_end and not lost:
                reply = f"FRAME {raw.hex()} {int(arrive - t)}"
        prev_end = None
        proc.stdin.write(reply + "\n")
        proc.stdin.flush()


def test_hello_world_ack():
    rc, st, got, r, err, log = run(11, 200)
    assert rc == 0 and got == [(P.Kind.DEMO, b"Hello world")]
    assert st["data"] == 1 and st["end"] == 1 and st["nacks"] == 0 and st["end_to"] == 0
    assert "ACK" in err


def test_corrupted_fragment_gives_nack_then_retransmit_ack():
    rc, st, got, r, err, log = run(11, 200, corrupt=1)
    assert rc == 0 and got == [(P.Kind.DEMO, b"Hello world")]
    assert st["nacks"] == 1 and st["data"] == 2 and st["end"] == 2
    assert r.messages_ok == 1 and r.asm._records  # CRC failure was seen, then repaired


def test_multi_fragment_lossless():
    rc, st, got, *_ = run(1000, 200)
    assert rc == 0 and len(got) == 1 and len(got[0][1]) == 1000
    assert st["data"] == 5 and st["nacks"] == 0 and st["end_to"] == 0


def test_lost_data_fragment_is_requested_again():
    rc, st, got, *_ = run(1000, 200, up_drop={1})
    assert rc == 0 and len(got) == 1 and st["nacks"] == 1 and st["data"] == 6


def test_lost_end_is_retried_without_resending_data():
    rc, st, got, *_ = run(11, 200, up_drop={1})           # frame 0 DATA, frame 1 END
    assert rc == 0 and st["data"] == 1 and st["end"] == 2 and st["end_to"] == 1


def test_lost_ack_gets_second_ack_without_double_delivery():
    rc, st, got, *_ = run(11, 200, down_drop={0})
    assert rc == 0 and len(got) == 1 and st["end"] == 2


def test_all_data_lost_end_creates_nack_from_zero():
    rc, st, got, *_ = run(600, 200, up_drop={0, 1, 2})
    assert rc == 0 and len(got) == 1 and st["nacks"] == 1


def test_large_message_more_than_32_fragments():
    rc, st, got, *_ = run(60 * 100, 100)
    assert rc == 0 and len(got[0][1]) == 6000 and st["nacks"] == 0
    rc, st, got, *_ = run(60 * 100, 100, up_drop=set(range(0, 40)))
    assert rc == 0 and len(got) == 1 and st["nacks"] == 2   # 32 + 8 missing


@pytest.mark.parametrize("seed", range(8))
def test_random_loss_30_percent_still_delivers(seed):
    rc, st, got, *_ = run(900, 200, p_loss=0.3, seed=seed)
    assert rc == 0 and len(got) == 1 and len(got[0][1]) == 900


def test_dead_router_times_out_after_bounded_attempts():
    rc, st, got, *_ = run(11, 200, p_loss=1.0)
    assert rc == -110 and st["end"] == 5 and got == []


def test_feedback_fits_timeout_at_slowest_settings_with_duty_cycle():
    rc, st, got, *_ = run(500, 200, sf=12, bw=125, duty=10)
    assert rc == 0 and st["end_to"] == 0 and len(got) == 1


@pytest.mark.parametrize("sf,bw", [(7, 125), (9, 250), (11, 125), (12, 500)])
def test_other_phy_settings(sf, bw):
    rc, st, got, *_ = run(450, 200, sf=sf, bw=bw)
    assert rc == 0 and st["end_to"] == 0
