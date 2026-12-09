"""UDP path regression tests: delivery ownership and non-swallowed errors."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time

from gyrfalcon.core.sim import Simulator
from gyrfalcon.net.packet import Packet
from gyrfalcon.net.udp_path import UdpPath, _packet_to_dict


def _path(sim: Simulator) -> UdpPath:
    return UdpPath(sim, local_addr=("127.0.0.1", 0),
                   remote_addr=("127.0.0.1", 1), name="udp-test")


def _sender() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def _send(sock: socket.socket, path: UdpPath, psn: int) -> None:
    pkt = Packet(conn=1, psn=psn, flow=2)
    data = json.dumps(_packet_to_dict(pkt)).encode("utf-8")
    sock.sendto(data, path._sock.getsockname())


def _wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def test_received_packets_wait_for_the_simulator_thread():
    """The UDP thread may enqueue, but the callback must run on the simulator thread."""
    sim = Simulator(seed=1)
    path = _path(sim)
    sock = _sender()
    seen: list[tuple[int, int]] = []
    owner = threading.get_ident()
    path.attach(lambda pkt: seen.append((threading.get_ident(), pkt.psn)))
    try:
        _send(sock, path, 7)
        assert _wait_for(lambda: sim.pending > 0), "receive thread posted no delivery work"
        assert seen == [], "receive thread invoked the callback directly"
        sim.run()
        assert seen == [(owner, 7)]
    finally:
        sock.close()
        path.close()


def test_callback_errors_are_logged_and_later_packets_still_arrive(caplog):
    """A failing callback is reported, and neither the loop nor the next packet is lost."""
    sim = Simulator(seed=1)
    path = _path(sim)
    sock = _sender()
    seen: list[int] = []

    def deliver(pkt: Packet) -> None:
        seen.append(pkt.psn)
        if pkt.psn == 7:
            raise RuntimeError("callback boom")

    path.attach(deliver)
    try:
        with caplog.at_level(logging.ERROR, logger="gyrfalcon.net.udp_path"):
            _send(sock, path, 7)
            _send(sock, path, 8)
            deadline = time.monotonic() + 3.0
            while len(seen) < 2 and time.monotonic() < deadline:
                sim.run()
                time.sleep(0.005)
        assert sorted(seen) == [7, 8]
        assert "delivery callback failed" in caplog.text
        assert "psn=7" in caplog.text
    finally:
        sock.close()
        path.close()


def test_send_errors_are_logged_and_do_not_escape(caplog):
    """A dead socket is an operational error, not an exception through the simulator."""
    sim = Simulator(seed=1)
    path = _path(sim)
    path.close()
    with caplog.at_level(logging.ERROR, logger="gyrfalcon.net.udp_path"):
        path.send(Packet(conn=1, psn=9))
    assert "failed to send" in caplog.text
    assert [e for e in sim.bus.events if e["type"] == "pkt_send"]
