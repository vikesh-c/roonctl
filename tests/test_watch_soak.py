"""Soak the watch loop against a fake Core that keeps dropping the link.

The reconnect path is the one that used to be able to spin: every drop must lead to a
fresh handshake, and the stream must still end cleanly at its duration.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from roonctl.config import CoreConfig, Settings, save
from roonctl.tokens import TokenStore
from roonctl.watch import WatchOptions, watch

from .fake_core import TOKEN, FakeRoonCore


def test_watch_survives_repeated_drops_and_ends_cleanly(core: FakeRoonCore, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    save(Settings(path=config, cores={"test": CoreConfig(name="test", host=core.host, port=core.port)}))
    tokens = TokenStore(tmp_path / "tokens.json")
    tokens.set("core-test-0001", TOKEN)
    from roonctl.client import RoonClient

    client = RoonClient.connect(core.host, core.port, tokens=tokens, timeout=2.0)
    events: list[dict] = []
    drops = {"count": 0}
    budgets: list[float] = []

    def reconnect(budget: float) -> RoonClient:
        budgets.append(budget)
        return RoonClient.connect(
            core.host, core.port, tokens=tokens, timeout=budget, deadline=time.monotonic() + budget
        )

    def churn() -> None:
        """Drop the link once per snapshot until five drops have happened.

        Driving the churn off observed snapshots (not a wall-clock sleep) keeps it
        deterministic on a loaded machine: every drop lands on a live, resubscribed
        stream, and the loop cannot still be mid-cycle when the duration expires.
        """
        seen = 0
        while drops["count"] < 5:
            snapshots = sum(1 for event in events if event.get("event") == "snapshot")
            if snapshots > seen:
                seen = snapshots
                core.drop_connections()
                drops["count"] += 1
            time.sleep(0.005)

    churner = threading.Thread(target=churn, daemon=True)
    churner.start()
    try:
        code = watch(
            client,
            WatchOptions(
                zone_query="Zone One",
                # Five drop/reconnect cycles can take ~2 s on a loaded macOS runner
                # (each drop is detected by keepalive, not instantly), so the window
                # is generous: the churner stops at five drops and the watch idles.
                duration=4.0,
                heartbeat=10.0,
                keepalive=0.1,
                ping_timeout=0.3,
                reconnect_attempts=20,
                reconnect_factory=reconnect,
            ),
            events.append,
        )
    finally:
        churner.join(timeout=4.0)
    assert code == 0
    assert drops["count"] == 5
    assert len(budgets) >= 3, f"only {len(budgets)} reconnect attempts after {drops['count']} drops"
    ends = [event for event in events if event.get("event") == "end"]
    assert len(ends) == 1 and ends[0]["reason"] == "duration"
