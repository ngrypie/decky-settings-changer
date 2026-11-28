"""Power-state monitoring: AC detection via sysfs, eGPU check, profile computation.

The Linux power_supply sysfs tree is the single source of truth for the AC
state.  Steam's battery events are NOT used here — using two independent AC
sources risks them disagreeing.  The frontend only *displays* the state this
module emits.
"""

import asyncio
import os
from typing import Optional

import decky

from . import constants
from .egpu import (
    AllWaysEGPUDetector,
    CompositeEGPUDetector,
    EGPUBuddyDetector,
)


class PowerMonitor:
    """Handles AC detection, eGPU presence, and profile computation."""

    def __init__(self, plugin: "Plugin"):  # type: ignore[name-defined]
        self._plugin = plugin
        # Build the composite detector with both strategies:
        # 1) all-ways-egpu (most reliable on Steam Deck)
        # 2) EGPU-Buddy plugin methods (NVIDIA lspci + AMD/Intel egpu-detect)
        self._egpu_detector = CompositeEGPUDetector([
            AllWaysEGPUDetector(logger=decky.logger),
            EGPUBuddyDetector(logger=decky.logger),
        ])
        self._power_event: Optional[asyncio.Event] = None

    # --- State sources --------------------------------------------------------

    def _read_ac_online(self) -> bool:
        """Detect AC connection by scanning /sys/class/power_supply.

        Primary signal: a `mains` (or AC*/ADP*) device reporting online=1.
        Fallback: the battery reports `charging` or `full` — on the Deck a
        full battery only stays in this state while the charger is attached.
        """
        base = "/sys/class/power_supply"
        if not os.path.isdir(base):
            return False

        battery_charging = False
        try:
            entries = os.listdir(base)
        except OSError:
            return False

        for name in entries:
            dev = os.path.join(base, name)
            dev_type = self._read_sysfile(os.path.join(dev, "type")).lower()

            if dev_type == "mains" or name.upper().startswith(("AC", "ADP")):
                if self._read_sysfile(os.path.join(dev, "online")).strip() == "1":
                    return True

            if dev_type == "battery":
                status = self._read_sysfile(os.path.join(dev, "status")).lower()
                if status in ("charging", "full"):
                    battery_charging = True

        return battery_charging

    @staticmethod
    def _read_sysfile(path: str) -> str:
        try:
            with open(path, "r", errors="ignore") as f:
                return f.read().strip()
        except OSError:
            return ""

    async def _check_egpu(self) -> bool:
        """Detect a connected external GPU using all available strategies."""
        return await self._egpu_detector.check()

    # --- Profile computation ---------------------------------------------------

    async def _recompute(self) -> bool:
        """Recompute the power profile. Returns True if anything changed."""
        p = self._plugin
        old = (p.current_profile, p.is_plugged_in, p.has_egpu)

        try:
            p.is_plugged_in = self._read_ac_online()
            p.has_egpu = await self._check_egpu()

            if p.has_egpu:
                p.current_profile = constants.PROFILE_EGPU
            elif p.is_plugged_in:
                p.current_profile = constants.PROFILE_AC
            else:
                p.current_profile = constants.PROFILE_BATTERY
        except Exception as e:
            decky.logger.error(f"Error updating power state: {e}")
            return False

        new = (p.current_profile, p.is_plugged_in, p.has_egpu)
        changed = old != new
        if changed:
            decky.logger.info(
                f"Power state changed: profile={p.current_profile}, "
                f"plugged={p.is_plugged_in}, egpu={p.has_egpu}"
            )
            await self._emit_power_state()
        return changed

    async def _emit_power_state(self):
        """Push the current power state to the frontend."""
        try:
            await decky.emit("power_state_changed", self._power_state_dict())
        except Exception as e:
            decky.logger.error(f"Error emitting power state: {e}")

    def _power_state_dict(self) -> dict:
        p = self._plugin
        return {
            "profile": p.current_profile,
            "isPluggedIn": p.is_plugged_in,
            "hasEgpu": p.has_egpu,
        }

    # --- Reacting to changes ----------------------------------------------------

    async def _check_and_switch(self):
        """Recompute state and switch the running game's config if it changed."""
        try:
            old_profile = self._plugin.current_profile
            changed = await self._recompute()
            if changed and old_profile != self._plugin.current_profile:
                game_id = self._plugin.session.ensure_running_game()
                if game_id:
                    decky.logger.info(
                        f"Profile changed {old_profile} -> "
                        f"{self._plugin.current_profile}, applying preset..."
                    )
                    await self._plugin.session.apply_to_running_game()
            # If the game exited without an end event, drop the stale session.
            await self._plugin.session.check_stale()
        except Exception as e:
            decky.logger.error(f"Error in power state monitor: {e}")

    async def _power_event_worker(self):
        """Debounced worker that reacts to bursts of udev events."""
        while True:
            await self._power_event.wait()
            await asyncio.sleep(constants.POWER_EVENT_DEBOUNCE_S)
            self._power_event.clear()
            await self._check_and_switch()

    async def _poll_power_state(self):
        """Fallback: periodically poll when udev events are unavailable."""
        decky.logger.info(
            f"Power state polling fallback active "
            f"(every {constants.POWER_POLL_INTERVAL_S:.0f}s)"
        )
        while True:
            await asyncio.sleep(constants.POWER_POLL_INTERVAL_S)
            await self._check_and_switch()

    async def run(self):
        """React to power/eGPU changes via udev, falling back to polling."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "udevadm",
                "monitor",
                "--subsystem-match=power_supply",
                "--subsystem-match=pci",
                "--subsystem-match=drm",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except Exception as e:
            decky.logger.warning(
                f"udevadm unavailable ({e}); using polling fallback"
            )
            await self._poll_power_state()
            return

        decky.logger.info("Power state event monitor active (udev)")
        self._power_event = asyncio.Event()
        self._plugin.spawn_task(self._power_event_worker(), "power-event-worker")

        try:
            while True:
                try:
                    line = await proc.stdout.readline()
                except Exception:
                    break
                if not line:
                    break
                self._power_event.set()
        finally:
            try:
                proc.terminate()
            except Exception as e:
                decky.logger.debug(f"Could not terminate udevadm: {e}")

        decky.logger.warning("udev monitor ended; using polling fallback")
        await self._poll_power_state()
