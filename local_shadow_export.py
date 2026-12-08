"""Optional best-effort, local-only research telemetry. No provider or trade calls."""
import json
import math
import os
import socket
import uuid


class Exporter:
    def __init__(self, path=""):
        self.path = path if isinstance(path, str) and os.path.isabs(path) and len(os.fsencode(path)) < 104 else ""
        self.sock = None
        self.epoch = uuid.uuid4().hex if self.path else ""
        self.sequence = 0
        self.dropped = 0

    def emit(self, kind, timestamp, price, asset_id, captured_at):
        if not self.path:
            return
        self.sequence += 1
        try:
            if kind not in ("tick", "sample") or type(asset_id) is not int or asset_id <= 0:
                raise ValueError("Unattributed event")
            if not all(math.isfinite(x) and x > 0 for x in (timestamp, price, captured_at)) or captured_at > timestamp:
                raise ValueError("Invalid event")
            event = dict(version=1, epoch=self.epoch, sequence=self.sequence,
                         kind=kind, timestamp=timestamp, price=price,
                         asset_id=asset_id, captured_at=captured_at,
                         dropped=self.dropped, source="ws")
            if self.sock is None:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                self.sock.setblocking(False)
            self.sock.sendto(json.dumps(event, separators=(",", ":"), allow_nan=False).encode(), self.path)
        except Exception:
            # Research telemetry must never alter production control flow.
            self.dropped += 1

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None
