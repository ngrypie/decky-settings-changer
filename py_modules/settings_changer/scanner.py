"""File-system scanning for game configuration files.

Covers, in order of specificity:
  1. known per-game paths from constants.GAME_CONFIG_PATHS;
  2. the game's install tree (keyword-based);
  3. the Proton prefix (Windows AppData / Documents / Saved Games);
  4. native Linux config directories (~/.config, ~/.local/share).

The tree walks are CPU/disk bound, so the public entry point runs them in a
worker thread and never blocks the event loop.
"""

import asyncio
import os
from typing import List, Optional

import decky

from . import constants


class ConfigScanner:
    """Handles directory-tree scanning for game config files."""

    def __init__(self, plugin: "Plugin"):  # type: ignore[name-defined]
        self._plugin = plugin

    def _is_plugin_artifact(self, path: str) -> bool:
        """Whether a path is one of our own backup/temp files."""
        lower = path.lower()
        return any(marker in lower for marker in constants.CONFIG_SKIP_FILE_MARKERS)

    # --- Tree walk (synchronous; called from a worker thread) ----------------

    def _scan_tree_for_configs(
        self,
        base_dir: str,
        max_depth: int = 4,
        require_keywords: bool = True,
    ) -> List[str]:
        """Walk a directory tree and return files that look like game settings."""
        found: List[str] = []
        if not base_dir or not os.path.isdir(base_dir):
            return found

        base = os.path.normpath(base_dir)

        for root, dirs, files in os.walk(base):
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".") and d.lower() not in constants.CONFIG_SKIP_DIR_NAMES
            ]

            rel = os.path.relpath(root, base)
            depth = 0 if rel == os.curdir else rel.count(os.sep) + 1
            if depth >= max_depth:
                dirs[:] = []

            for filename in files:
                lower_name = filename.lower()
                full_path = os.path.join(root, filename)
                if self._is_plugin_artifact(full_path):
                    continue
                if not (
                    lower_name.endswith(constants.CONFIG_EXTENSIONS)
                    or any(k in lower_name for k in constants.CONFIG_NAME_KEYWORDS)
                ):
                    continue

                try:
                    if os.path.getsize(full_path) > constants.CONFIG_MAX_FILE_SIZE:
                        continue
                    with open(full_path, "rb") as f:
                        raw = f.read(4096)
                except OSError:
                    continue

                if not require_keywords:
                    found.append(full_path)
                    continue

                # Windows games frequently write settings as UTF-16; strip
                # null bytes so keyword matching works for those too.
                content = raw.replace(b"\x00", b"").decode("utf-8", errors="ignore").lower()
                if any(key in content for key in constants.CONFIG_CONTENT_KEYWORDS):
                    decky.logger.debug(f"Config candidate: {full_path}")
                    found.append(full_path)

        return found

    def _find_config_files_sync(self, game_path: str, app_id: Optional[str]) -> List[str]:
        config_files: List[str] = []
        seen: set[str] = set()

        def add(path: str):
            if not path or path in seen or self._is_plugin_artifact(path):
                return
            seen.add(path)
            config_files.append(path)

        # 1) Known per-game paths (relative to the install root).
        if app_id and game_path:
            for relative_path in constants.GAME_CONFIG_PATHS.get(app_id, []):
                full_path = os.path.join(game_path, relative_path)
                decky.logger.debug(f"Known path check: {full_path}")
                if os.path.exists(full_path):
                    add(full_path)

        # 2) The game's install tree.
        if game_path and os.path.exists(game_path):
            for found in self._scan_tree_for_configs(game_path, max_depth=4):
                add(found)

        # 3) The Proton prefix, if this is a Proton game.
        if app_id:
            prefix = self._plugin.steam.get_compatdata_prefix(app_id)
            if prefix:
                for relative_dir in constants.PROTON_PREFIX_CONFIG_DIRS:
                    for found in self._scan_tree_for_configs(
                        os.path.join(prefix, relative_dir), max_depth=5
                    ):
                        add(found)

        # 4) Native Linux config directories, named after the game folder.
        native_name = os.path.basename(game_path.rstrip("/")) if game_path else ""
        if native_name:
            for base in constants.NATIVE_CONFIG_DIRS:
                candidate = os.path.join(os.path.expanduser(base), native_name)
                for found in self._scan_tree_for_configs(candidate, max_depth=3):
                    add(found)

        return config_files

    # --- Public async entry point ----------------------------------------------

    async def find_config_files(self, game_path: str, app_id: Optional[str] = None) -> List[str]:
        """Find game config files in the install dir, Proton prefix and native dirs."""
        decky.logger.info(
            f"Scanning for config files: game_path={game_path!r}, app_id={app_id!r}"
        )
        try:
            config_files = await asyncio.to_thread(
                self._find_config_files_sync, game_path, app_id
            )
        except Exception as e:
            decky.logger.error(f"Config scan failed: {e}")
            return []
        decky.logger.info(
            f"Config scan finished: {len(config_files)} file(s) found"
        )
        return config_files
