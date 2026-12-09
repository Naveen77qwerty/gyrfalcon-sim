"""UDP-based path for running the same state machines over real sockets."""
from __future__ import annotations

import json
import logging
import queue
import socket
import threading
from collections.abc import Callable
from typing import Any

from gyrfalcon.net.packet import Packet

_LOG = logging.getLogger(__name__)


def _packet_to_dict(pkt: Packet) -> dict[str, Any]:
    return {
        "conn": pkt.conn,
        "psn": pkt.psn,
        "kind": pkt.kind,
        "flow": pkt.flow,
        "rsn": pkt.rsn,
        "retx": pkt.retx,
        "size": pkt.size,
        "payload": pkt.payload.decode("latin-1") if pkt.payload else "",
        "path_id": pkt.path_id,
        "t1": pkt.t1,
        "t2": pkt.t2,
        "t3": pkt.t3,
        "t4": pkt.t4,
        "xmit_ts": pkt.xmit_ts,
        "base_psn": pkt.base_psn,
        "bitmap": pkt.bitmap,
        "rx_buf": pkt.rx_buf,
        "nack_psn": pkt.nack_psn,
        "orig_xmit_ts": pkt.orig_xmit_ts,
        "is_response": pkt.is_response,
        "extra": pkt.extra,
    }


def _dict_to_packet(d: dict[str, Any]) -> Packet:
    payload = d.get("payload", "")
    return Packet(
        conn=d.get("conn", 0),
        psn=d.get("psn", 0),
        kind=d.get("kind", "data"),
        flow=d.get("flow", 0),
        rsn=d.get("rsn"),
        retx=bool(d.get("retx", False)),
        size=d.get("size", 1500),
        payload=payload.encode("latin-1") if isinstance(payload, str) else payload,
        path_id=d.get("path_id", 0),
        t1=d.get("t1"),
        t2=d.get("t2"),
        t3=d.get("t3"),
        t4=d.get("t4"),
        xmit_ts=d.get("xmit_ts"),
        base_psn=d.get("base_psn", 0),
        bitmap=d.get("bitmap", 0),
        rx_buf=d.get("rx_buf", 0.0),
        nack_psn=d.get("nack_psn"),
        orig_xmit_ts=d.get("orig_xmit_ts"),
        is_response=bool(d.get("is_response", False)),
        extra=d.get("extra") or {},
    )


class UdpPath:
    def __init__(
        self,
        sim,
        local_addr: tuple[str, int],
        remote_addr: tuple[str, int],
        name: str = "udp",
        path_id: int = 0,
        **_kwargs,
    ) -> None:
        self.sim = sim
        self.name = name
        self.path_id = path_id
        self.local_addr = local_addr
        self.remote_addr = remote_addr
        self._deliver: Callable[[Packet], None] | None = None
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(local_addr)
        self._sock.settimeout(0.01)
        # The receive thread only enqueues. The simulator owns the callback and drains this
        # queue on its own thread, so packet delivery never races protocol state.
        self._inbox: queue.Queue[Packet] = queue.Queue()
        self._drain_lock = threading.Lock()
        self._drain_pending = False
        self._running = True
        self._thread = threading.Thread(target=self._recv_loop, daemon=True)
        self._thread.start()

    def attach(self, deliver: Callable[[Packet], None]) -> None:
        self._deliver = deliver

    def kill(self) -> None:
        self.sim.bus.emit("path_kill", conn=0, path=self.path_id)

    def slow(self, factor: float) -> None:
        self.sim.bus.emit("path_slow", conn=0, path=self.path_id, factor=factor)

    def unslow(self) -> None:
        self.sim.bus.emit("path_slow", conn=0, path=self.path_id, factor=1.0)

    def revive(self) -> None:
        pass

    def send(self, pkt: Packet) -> None:
        pkt.path_id = self.path_id
        conn = pkt.conn
        self.sim.bus.emit(
            "pkt_send",
            conn=conn,
            flow=pkt.flow,
            psn=pkt.psn,
            rsn=pkt.rsn,
            retx=pkt.retx,
            size=pkt.size,
            kind=pkt.kind,
            path=self.path_id,
            is_response=pkt.is_response,
        )
        try:
            data = json.dumps(_packet_to_dict(pkt)).encode("utf-8")
            self._sock.sendto(data, self.remote_addr)
        except Exception:
            _LOG.exception(
                "%s: failed to send conn=%s flow=%s psn=%s to %s",
                self.name, pkt.conn, pkt.flow, pkt.psn, self.remote_addr,
            )

    def _schedule_drain(self) -> None:
        """Post one queue-drain event on the simulator thread.

        Called by the receive thread. The pending flag coalesces a burst of datagrams into a
        single scheduled callback, while the simulator's thread-safe `schedule` makes the
        cross-thread post itself safe.
        """
        with self._drain_lock:
            if self._drain_pending:
                return
            self._drain_pending = True
        try:
            self.sim.schedule(0.0, self._drain_inbox)
        except Exception:
            with self._drain_lock:
                self._drain_pending = False
            _LOG.exception("%s: could not schedule packet delivery", self.name)

    def _drain_inbox(self) -> None:
        """Deliver queued packets. Runs only on the thread that owns the simulator."""
        while True:
            while True:
                try:
                    pkt = self._inbox.get_nowait()
                except queue.Empty:
                    break
                deliver = self._deliver
                if deliver is None:
                    continue
                try:
                    deliver(pkt)
                except Exception:
                    # A bad callback must not take down the socket thread or the simulation.
                    # Report the packet that failed so the error can actually be traced.
                    _LOG.exception(
                        "%s: delivery callback failed for conn=%s flow=%s psn=%s kind=%s",
                        self.name, pkt.conn, pkt.flow, pkt.psn, pkt.kind,
                    )
            # Packets can arrive while the loop above is running. Only clear the flag once
            # the queue is really empty; otherwise drain again under the same pending flag.
            with self._drain_lock:
                if self._inbox.empty():
                    self._drain_pending = False
                    return

    def _recv_loop(self) -> None:
        while self._running:
            try:
                data, _addr = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except Exception:
                if self._running:
                    _LOG.exception("%s: receive failed", self.name)
                break
            try:
                d = json.loads(data.decode("utf-8"))
                pkt = _dict_to_packet(d)
            except Exception:
                _LOG.warning("%s: dropped malformed UDP packet", self.name, exc_info=True)
                continue
            self._inbox.put(pkt)
            self._schedule_drain()

    def close(self) -> None:
        self._running = False
        try:
            self._sock.close()
        except Exception:
            _LOG.exception("%s: failed to close socket", self.name)
