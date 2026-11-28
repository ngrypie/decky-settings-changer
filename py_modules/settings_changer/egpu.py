"""eGPU detection strategies — Strategy pattern for pluggable detectors."""

import asyncio
import glob
import os
import re
from abc import ABC, abstractmethod
from typing import Optional

from . import constants


class EGPUDetector(ABC):
    """Base interface for eGPU detection strategies."""

    @abstractmethod
    async def check(self) -> bool:
        """Return True if an eGPU is detected, False otherwise."""
        ...


class AllWaysEGPUDetector(EGPUDetector):
    """Detects an eGPU via all-ways-egpu bus IDs or PCI GPU count.

    Strategy 1 (most reliable on Steam Deck): if all-ways-egpu has configured
    bus IDs, an eGPU is present iff one of them exists under /sys/bus/pci.
    Strategy 2 (fallback): count display-class PCI devices; more than one
    means an external GPU is attached.
    """

    def __init__(self, logger=None):
        self._logger = logger

    async def check(self) -> bool:
        bus_ids = self._read_egpu_bus_ids()
        if bus_ids:
            for bus_id in bus_ids:
                if os.path.exists(f"/sys/bus/pci/devices/{bus_id}"):
                    if self._logger:
                        self._logger.info(
                            f"eGPU detected via all-ways-egpu bus id {bus_id}"
                        )
                    return True
            if self._logger:
                self._logger.info(
                    f"No eGPU present (all-ways-egpu configured: {bus_ids})"
                )
            return False

        gpu_count = self._count_pci_gpus()
        if gpu_count > 1:
            if self._logger:
                self._logger.info(
                    f"eGPU detected via PCI GPU count ({gpu_count})"
                )
            return True

        if self._logger:
            self._logger.info("No eGPU detected (all-ways-egpu strategy)")
        return False

    def _read_egpu_bus_ids(self) -> list[str]:
        """Read configured eGPU bus IDs (deduplicated, normalized to 0000:..)."""
        paths = [os.path.expanduser(p) for p in constants.EGPU_BUS_IDS_FILES]
        paths.extend(glob.glob("/home/*/.config/all-ways-egpu/egpu-bus-ids"))

        bus_ids: list[str] = []
        seen: set[str] = set()
        for path in paths:
            try:
                with open(path, "r", errors="ignore") as f:
                    content = f.read()
            except OSError:
                continue
            for line in content.splitlines():
                tokens = line.split()
                if not tokens:
                    continue
                token = tokens[0]
                if re.match(r"^[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]$", token):
                    token = "0000:" + token
                if not re.match(
                    r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]$",
                    token,
                ):
                    continue
                token = token.lower()
                if token not in seen:
                    seen.add(token)
                    bus_ids.append(token)
        return bus_ids

    def _count_pci_gpus(self) -> int:
        """Count display-class (0300/0302/0380) PCI devices."""
        try:
            devices = os.listdir("/sys/bus/pci/devices")
        except OSError:
            return 0

        count = 0
        for dev in devices:
            class_path = os.path.join("/sys/bus/pci/devices", dev, "class")
            try:
                with open(class_path, "r", errors="ignore") as f:
                    cls = f.read().strip().lower()
            except OSError:
                continue
            if any(cls.startswith(p) for p in constants.PCI_GPU_CLASS_PREFIXES):
                count += 1
        return count


class EGPUBuddyDetector(EGPUDetector):
    """Detects an eGPU via EGPU-Buddy plugin methods.

    Tries, in order:
      1) NVIDIA eGPU via `lspci -Dn` (VGA class 0300, vendor 10de);
      2) AMD/Intel eGPU via the egpu-detect helper script;
      3) generic fallback: any display-class PCI device that is not the
         one driving the built-in panel.
    """

    # `lspci -Dn` line: "<bdf> 0300: <vendor>:<device>"
    GPU_RE = re.compile(r"^(\S+) 0300: 10de:")

    def __init__(self, logger=None):
        self._logger = logger

    async def check(self) -> bool:
        bdf = await self._nvidia_bdf()
        if bdf:
            if self._logger:
                self._logger.info(f"NVIDIA eGPU detected via lspci: {bdf}")
            return True

        result = await self._generic_egpu()
        if result:
            bdf, vendor, card = result
            if self._logger:
                self._logger.info(
                    f"AMD/Intel eGPU detected via egpu-detect: "
                    f"bdf={bdf}, vendor={vendor}, card={card}"
                )
            return True

        if self._egpu_on_bus():
            if self._logger:
                self._logger.info("eGPU detected via generic on-bus scan")
            return True

        if self._logger:
            self._logger.info("No eGPU detected (EGPU-Buddy strategy)")
        return False

    async def _nvidia_bdf(self) -> str:
        """Find an NVIDIA GPU BDF via `lspci -Dn` (VGA class 0300, 10de)."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "lspci", "-Dn",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await proc.communicate()
        except Exception:
            return ""

        out = stdout.decode(errors="ignore")
        for line in out.splitlines():
            m = self.GPU_RE.match(line)
            if m:
                return m.group(1)
        return ""

    async def _generic_egpu(self) -> Optional[tuple[str, str, str]]:
        """Find an AMD/Intel eGPU via the egpu-detect helper.

        Returns (bdf, vendor, card) or None if not found.
        """
        if not os.path.exists(constants.EGPU_DETECT_PATH):
            return None

        try:
            proc = await asyncio.create_subprocess_exec(
                constants.EGPU_DETECT_PATH,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await proc.communicate()
        except Exception:
            return None

        parts = stdout.decode(errors="ignore").split()
        if len(parts) >= 2 and parts[1] in ("amd", "intel"):
            return (parts[0], parts[1], parts[2] if len(parts) > 2 else "")
        return None

    def _egpu_on_bus(self) -> bool:
        """Find a display-class PCI device that is not the built-in GPU.

        The built-in GPU is identified as the one driving the eDP (internal
        panel). Any other display-class device is assumed to be an eGPU.
        """
        internal = ""
        for conn in glob.glob("/sys/class/drm/card*-eDP-*"):
            device_dir = os.path.join(conn.rsplit("-eDP-", 1)[0], "device")
            internal = os.path.basename(os.path.realpath(device_dir))
            break

        for d in sorted(glob.glob("/sys/bus/pci/devices/*")):
            if os.path.basename(d) == internal:
                continue
            try:
                with open(os.path.join(d, "class")) as f:
                    cls = f.read().strip()
            except OSError:
                continue
            if any(cls.startswith(p) for p in constants.PCI_GPU_CLASS_PREFIXES):
                return True
        return False


class CompositeEGPUDetector(EGPUDetector):
    """Runs multiple detectors in order; returns True if any reports an eGPU.

    Returns False only when every detector reports absence.
    """

    def __init__(self, detectors: list[EGPUDetector]):
        self._detectors = detectors

    async def check(self) -> bool:
        for detector in self._detectors:
            try:
                if await detector.check():
                    return True
            except Exception:
                # A broken strategy must not take the others down with it.
                continue
        return False
