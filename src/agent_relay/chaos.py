from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path
from typing import Any


class ChaosController:
    """Test-only fault injector.

    A JSON control file names one order and one checkpoint. The first time the
    worker reaches that checkpoint it records a marker and SIGKILLs its own
    process. That is deliberately harsher than an exception: no finally blocks,
    no flush, no graceful activity completion.
    """

    def __init__(self, control_file: str | None):
        self.control_file = Path(control_file) if control_file else None

    def checkpoint(self, point: str, order_id: str) -> None:
        if self.control_file is None:
            return

        # A heartbeat before the kill makes recovery bounded by the heartbeat
        # timeout instead of the much longer start-to-close timeout.
        try:
            from temporalio import activity

            if activity.in_activity():
                activity.heartbeat({"chaos_point": point, "order_id": order_id})
        except Exception:
            pass

        try:
            data: dict[str, Any] = json.loads(self.control_file.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return

        if data.get("fired"):
            return
        if data.get("order_id") != order_id or data.get("kill_at") != point:
            return

        fired = dict(data)
        fired["fired"] = True
        fired["fired_at"] = time.time()
        tmp = self.control_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(fired))
        os.replace(tmp, self.control_file)

        marker = Path(data["marker"])
        marker.parent.mkdir(parents=True, exist_ok=True)
        with marker.open("w") as handle:
            json.dump(
                {
                    "order_id": order_id,
                    "kill_point": point,
                    "killed_at": fired["fired_at"],
                    "pid": os.getpid(),
                },
                handle,
            )
            handle.flush()
            os.fsync(handle.fileno())

        os.kill(os.getpid(), signal.SIGKILL)
        # Defensive fallback for platforms where SIGKILL is not immediate.
        os._exit(137)
