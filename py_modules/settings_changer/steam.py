"""Steam integration: library folders, game install paths, compatdata prefixes.

All methods here are synchronous: the I/O is small (a handful of tiny files)
and is only called from already-async callers that can tolerate a brief
block.  The heavy tree scanning lives in scanner.py and runs in a thread.
"""

import os
import re
from typing import List, Optional

import decky


class SteamUtils:
    """Handles all Steam-related path resolution."""

    def __init__(self, plugin: "Plugin"):  # type: ignore[name-defined]
        self._plugin = plugin

    def _get_steam_library_folders(self) -> List[str]:
        """Return all Steam library folders found in libraryfolders.vdf files.

        The bare Steam roots are appended as a fallback so a library that has
        not registered itself in libraryfolders.vdf is still found.
        """
        libraries: List[str] = []
        seen: set[str] = set()

        def add(path: str):
            normalized = path.replace("\\\\", "/")
            if normalized and normalized not in seen and os.path.isdir(normalized):
                seen.add(normalized)
                libraries.append(normalized)

        steam_dirs = [
            os.path.expanduser("~/.steam/steam"),
            os.path.expanduser("~/.steam"),
            os.path.expanduser("~/.local/share/Steam"),
            os.environ.get("STEAM_ROOT", ""),
        ]
        steam_dirs = [d for d in steam_dirs if d]

        for steam_dir in steam_dirs:
            if not os.path.exists(steam_dir):
                continue
            for vdf in (
                os.path.join(steam_dir, "steamapps", "libraryfolders.vdf"),
                os.path.join(steam_dir, "config", "libraryfolders.vdf"),
            ):
                if not os.path.exists(vdf):
                    continue
                try:
                    with open(vdf, "r", errors="ignore") as f:
                        content = f.read()
                except OSError:
                    continue
                for path in re.findall(r'"path"\s*"([^"]+)"', content):
                    add(path)

        # Fallback: the roots themselves are valid library locations.
        for steam_dir in steam_dirs:
            add(steam_dir)

        return libraries

    def get_game_install_path(self, app_id: str) -> str:
        """Get the install path for a Steam game by its AppID."""
        try:
            app_id = str(app_id)
            for library in self._get_steam_library_folders():
                manifest = os.path.join(
                    library, "steamapps", f"appmanifest_{app_id}.acf"
                )
                if not os.path.exists(manifest):
                    continue
                try:
                    with open(manifest, "r", errors="ignore") as f:
                        content = f.read()
                except OSError:
                    continue

                match = re.search(r'"installdir"\s*"([^"]*)"', content)
                if not match:
                    continue
                full_game_path = os.path.join(
                    library, "steamapps", "common", match.group(1)
                )
                if os.path.exists(full_game_path):
                    return full_game_path

            return ""
        except Exception as e:
            decky.logger.error(f"Error getting game install path: {e}")
            return ""

    def get_compatdata_prefix(self, app_id: str) -> str:
        """Return the Proton prefix (pfx) path for a Steam AppID, if any."""
        for library in self._get_steam_library_folders():
            prefix = os.path.join(
                library, "steamapps", "compatdata", str(app_id), "pfx"
            )
            if os.path.isdir(prefix):
                return prefix
        return ""

    def get_game_name(self, app_id: str) -> Optional[str]:
        """Get the display name for a game by its AppID.

        The search is anchored to the app's own "appid" entry in the ACF
        (the key/value pair that identifies the app), so an unrelated "name"
        key elsewhere in the file can never win.

        ACF layout:

            "AppState"
            {
                "appid"    "1091500"
                "name"     "Cyberpunk 2077"
                ...
            }

        i.e. the app id is the VALUE of the "appid" key, not a block header.
        """
        try:
            app_id = str(app_id)
            for library in self._get_steam_library_folders():
                manifest = os.path.join(
                    library, "steamapps", f"appmanifest_{app_id}.acf"
                )
                if not os.path.exists(manifest):
                    continue
                try:
                    with open(manifest, "r", errors="ignore") as f:
                        content = f.read()
                except OSError:
                    continue

                block_start = re.search(
                    rf'"appid"\s*"{re.escape(app_id)}"', content
                )
                if not block_start:
                    continue
                # The name key lives in the first lines of the block.
                tail = content[block_start.start(): block_start.start() + 4096]
                match = re.search(r'"name"\s*"([^"]*)"', tail)
                if match:
                    return match.group(1) or None

            return None
        except Exception as e:
            decky.logger.error(f"Error getting game name: {e}")
            return None

    def _detect_running_steam_app(self) -> Optional[str]:
        """Find a running Steam game by scanning process environments.

        Returns the first app id found (normally there is at most one game
        process).
        """
        try:
            pids = os.listdir("/proc")
        except OSError:
            return None

        for pid in pids:
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/comm", "r", errors="ignore") as f:
                    comm = f.read().strip().lower()
            except OSError:
                continue
            if comm.startswith("steam"):
                continue
            try:
                with open(f"/proc/{pid}/environ", "rb") as f:
                    data = f.read()
            except OSError:
                continue
            match = re.search(rb"SteamAppId=(\d+)", data)
            if match:
                app_id = match.group(1).decode()
                if app_id and app_id != "0":
                    return app_id
        return None
