"""A busy port moves to the next free one (app/serve.py pick_port)."""
from __future__ import annotations

import socket

from app import serve


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_free_port_is_used_as_is():
    port = _free_port()
    picked = serve.pick_port(["127.0.0.1"], port, {})
    assert picked is not None and picked[0] == port
    for s in picked[1]:
        s.close()


def test_moves_past_a_port_another_program_listens_on():
    holder = socket.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen()
    busy = holder.getsockname()[1]
    try:
        picked = serve.pick_port(["127.0.0.1"], busy, {busy: {999}})
        assert picked is not None and picked[0] > busy
        for s in picked[1]:
            s.close()
    finally:
        holder.close()


def test_skips_ports_listed_as_taken_and_the_avoided_one():
    port = _free_port()
    picked = serve.pick_port(["127.0.0.1"], port, {port: {1}}, avoid=port + 1)
    assert picked is not None and picked[0] == port + 2
    for s in picked[1]:
        s.close()


def test_nothing_free():
    port = _free_port()
    taken = {p: {1} for p in range(port, port + serve.PORT_SPAN)}
    assert serve.pick_port(["127.0.0.1"], port, taken) is None
