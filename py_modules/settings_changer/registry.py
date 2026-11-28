"""Windows registry (Proton prefix user.reg) save/restore.

Game settings that live in the Windows registry are stored in the Proton
prefix's user.reg file.  We snapshot only the game's own HKCU\\Software keys
(matched by name tokens) and merge them back on restore.

Restore is the heavy path (user.reg can be several MB): the whole
parse-merge-write cycle runs in a worker thread and the file is replaced
atomically (write to .tmp + os.replace), with a one-time backup.
"""

import asyncio
import os
import re
import shutil
from typing import List, Optional, Tuple

import decky

from . import constants


class ProtonRegistry:
    """Handles game-specific HKCU\\Software keys in the Proton user.reg."""

    def __init__(self, plugin: "Plugin"):  # type: ignore[name-defined]
        self._plugin = plugin

    def _get_user_reg_path(self, app_id: str) -> Optional[str]:
        """Absolute path to the prefix's HKCU registry file, if it exists."""
        prefix = self._plugin.steam.get_compatdata_prefix(app_id)
        if not prefix:
            return None
        path = os.path.join(prefix, "user.reg")
        return path if os.path.exists(path) else None

    # --- .reg parsing -----------------------------------------------------------

    @staticmethod
    def _parse_reg(text: str) -> Tuple[List[str], List[Tuple[str, List[str]]]]:
        """Split a Wine .reg file into (header_lines, ordered_sections)."""
        header: List[str] = []
        sections: List[Tuple[str, List[str]]] = []
        current = None
        for line in text.splitlines():
            match = constants.REG_SECTION_RE.match(line.strip())
            if match:
                path = match.group(1).replace("\\\\", "\\")
                sections.append((path, [line]))
                current = sections[-1][1]
            elif current is not None:
                current.append(line)
            else:
                header.append(line)
        return header, sections

    @staticmethod
    def _collapse_sections(
        sections: List[Tuple[str, List[str]]]
    ) -> List[Tuple[str, List[str]]]:
        """Merge repeated keys into a single block, keeping first-seen order."""
        order: List[str] = []
        headers: dict[str, List[str]] = {}
        bodies: dict[str, List[str]] = {}
        for path, block in sections:
            is_header = bool(block) and block[0].lstrip().startswith("[")
            header = block[:1] if is_header else []
            body = block[1:] if is_header else list(block)
            if path not in bodies:
                order.append(path)
                headers[path] = header
                bodies[path] = body
            else:
                bodies[path].extend(body)
        return [(path, headers[path] + bodies[path]) for path in order]

    # --- Game-key matching --------------------------------------------------------

    @staticmethod
    def _name_tokens(*names: Optional[str]) -> List[str]:
        """Alphanumeric tokens (len >= 3, without stopwords) from given names."""
        tokens: List[str] = []
        for name in names:
            if not name:
                continue
            for tok in re.findall(r"[a-z0-9]+", str(name).lower()):
                if (
                    len(tok) >= constants.REG_MATCH_MIN_TOKEN_LEN
                    and tok not in constants.REG_MATCH_STOPWORDS
                    and tok not in tokens
                ):
                    tokens.append(tok)
        return tokens

    @staticmethod
    def _section_matches(path: str, tokens: List[str]) -> bool:
        """Whether a registry key path belongs to the game.

        Matching is token-exact, not substring: each path segment is split
        into sub-tokens on non-alphanumeric characters and a match token must
        equal a whole sub-token ("war" matches "Warhammer" but not
        "hardware").
        """
        segments = [s.strip().lower() for s in path.split("\\") if s.strip()]
        if len(segments) < 2 or segments[0] != "software":
            return False
        if segments[1] in constants.REG_SKIP_TOP_LEVEL:
            return False
        subtokens: set[str] = set()
        for segment in segments[1:]:
            subtokens.update(re.findall(r"[a-z0-9]+", segment))
        return any(tok in subtokens for tok in tokens)

    # --- Snapshot save/restore ------------------------------------------------------

    async def save_snapshot(
        self, app_id: str, profile: str, game_name: Optional[str]
    ) -> int:
        """Extract the game's HKCU\\Software keys into the preset. Returns count."""
        if not app_id:
            return 0
        reg_path = self._get_user_reg_path(app_id)
        if not reg_path:
            return 0
        try:
            with open(reg_path, "r", errors="ignore") as f:
                _, sections = self._parse_reg(f.read())
        except OSError as e:
            decky.logger.error(f"Failed to read user.reg for {app_id}: {e}")
            return 0

        game_path = self._plugin.steam.get_game_install_path(app_id)
        folder = os.path.basename(game_path.rstrip("/")) if game_path else None
        tokens = self._name_tokens(game_name, folder)
        if not tokens:
            return 0

        matched = [
            (path, block) for path, block in sections if self._section_matches(path, tokens)
        ]
        if not matched:
            return 0
        matched = self._collapse_sections(matched)

        profile_dir = self._plugin.presets.profile_dir(app_id, profile)
        profile_dir.mkdir(parents=True, exist_ok=True)
        dest = profile_dir / constants.REG_SNAPSHOT_NAME
        header = [
            "WINE REGISTRY Version 2",
            ";; settings-changer registry snapshot",
            "",
        ]
        try:
            with open(dest, "w") as f:
                f.write("\n".join(header) + "\n")
                for _, block in matched:
                    f.write("\n".join(block) + "\n\n")
        except OSError as e:
            decky.logger.error(f"Failed to write registry snapshot: {e}")
            return 0

        decky.logger.info(
            f"Saved {len(matched)} registry key(s) for game {app_id}, "
            f"profile '{profile}'"
        )
        return len(matched)

    async def restore_snapshot(self, app_id: str, profile: str) -> int:
        """Merge the saved registry snapshot back into user.reg. Returns count."""
        profile_dir = self._plugin.presets.profile_dir(app_id, profile)
        snapshot = profile_dir / constants.REG_SNAPSHOT_NAME
        if not snapshot.exists():
            return 0
        reg_path = self._get_user_reg_path(app_id)
        if not reg_path:
            return 0

        try:
            return await asyncio.to_thread(self._restore_sync, app_id, reg_path, str(snapshot))
        except Exception as e:
            decky.logger.error(f"Failed to restore registry for {app_id}: {e}")
            return 0

    def _restore_sync(self, app_id: str, reg_path: str, snapshot_path: str) -> int:
        try:
            with open(snapshot_path, "r", errors="ignore") as f:
                saved_text = f.read()
        except OSError as e:
            decky.logger.error(f"Failed to read registry snapshot: {e}")
            return 0
        _, saved_sections = self._parse_reg(saved_text)
        if not saved_sections:
            return 0

        try:
            with open(reg_path, "r", errors="ignore", newline="") as f:
                current = f.read()
        except OSError as e:
            decky.logger.error(f"Failed to read user.reg: {e}")
            return 0

        header, current_sections = self._parse_reg(current)
        live = self._collapse_sections(current_sections)
        live_paths = [path for path, _ in live]
        live_headers = {path: block[:1] for path, block in live}
        live_bodies = {path: block[1:] for path, block in live}

        restored = 0
        new_paths: List[str] = []
        for path, block in self._collapse_sections(saved_sections):
            body = block[1:]
            if path in live_bodies:
                live_bodies[path] = body
            else:
                new_paths.append(path)
                live_headers[path] = block[:1]
                live_bodies[path] = body
            restored += 1

        backup = reg_path + constants.REG_BACKUP_SUFFIX
        if not os.path.exists(backup):
            shutil.copy2(reg_path, backup)

        parts = [
            "\n".join(live_headers[path] + live_bodies[path]).rstrip("\n")
            for path in live_paths + new_paths
        ]
        out = "\n".join(header).rstrip("\n")
        if out:
            out += "\n\n"
        out += "\n\n".join(parts) + "\n"
        # Keep the file's original line endings.
        if "\r\n" in current:
            out = out.replace("\n", "\r\n")

        tmp = reg_path + constants.TMP_SUFFIX
        with open(tmp, "w") as f:
            f.write(out)
        os.replace(tmp, reg_path)

        decky.logger.info(
            f"Restored {restored} registry key(s) for game {app_id}"
        )
        return restored
