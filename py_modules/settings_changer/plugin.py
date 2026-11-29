"""Decky Settings Changer — entry point for Decky Loader.

This is the Plugin facade: it owns the shared session state (power profile,
running game, cloud-ref markers) and wires together the sub-modules:

    power.py     AC/eGPU detection and profile computation
    egpu.py      eGPU detection strategies
    steam.py     Steam path resolution
    scanner.py   config file discovery
    presets.py   preset storage, manifests, cloud refs
    registry.py  Proton user.reg snapshot/restore
    session.py   game session lifecycle and launch flow

The public methods below (no underscore prefix) form the RPC surface exposed
to the frontend.
"""

import asyncio
import json
from pathlib import Path
from typing import Dict, Optional

import decky

from . import constants


class Plugin:
    """Decky Settings Changer — switches game config files by power profile."""

    def __init__(self):
        # Shared power state (single source of truth: sysfs + PCI).
        self.current_profile: str = constants.PROFILE_BATTERY
        self.is_plugged_in: bool = False
        self.has_egpu: bool = False

        # Running game.
        self.running_app_id: Optional[str] = None

        # Pre-session config snapshot markers (owned by presets).
        self.cloud_ref_app: Optional[str] = None
        self.cloud_ref_profile: Optional[str] = None
        self.cloud_ref_dir: Optional[str] = None

        # Background task bookkeeping.
        self._tasks: set[asyncio.Task] = set()

        # Sub-modules (lazy-initialized on first use).
        self._power = None    # type: Optional["PowerMonitor"]
        self._steam = None    # type: Optional["SteamUtils"]
        self._scanner = None  # type: Optional["ConfigScanner"]
        self._presets = None  # type: Optional["PresetStore"]
        self._registry = None  # type: Optional["ProtonRegistry"]
        self._session = None  # type: Optional["GameSession"]

    # --- Lazy sub-module accessors ------------------------------------------------

    @property
    def power(self) -> "PowerMonitor":  # type: ignore[name-defined]
        if self._power is None:
            from .power import PowerMonitor
            self._power = PowerMonitor(self)
        return self._power

    @property
    def steam(self) -> "SteamUtils":  # type: ignore[name-defined]
        if self._steam is None:
            from .steam import SteamUtils
            self._steam = SteamUtils(self)
        return self._steam

    @property
    def scanner(self) -> "ConfigScanner":  # type: ignore[name-defined]
        if self._scanner is None:
            from .scanner import ConfigScanner
            self._scanner = ConfigScanner(self)
        return self._scanner

    @property
    def presets(self) -> "PresetStore":  # type: ignore[name-defined]
        if self._presets is None:
            from .presets import PresetStore
            self._presets = PresetStore(self)
        return self._presets

    @property
    def registry(self) -> "ProtonRegistry":  # type: ignore[name-defined]
        if self._registry is None:
            from .registry import ProtonRegistry
            self._registry = ProtonRegistry(self)
        return self._registry

    @property
    def session(self) -> "GameSession":  # type: ignore[name-defined]
        if self._session is None:
            from .session import GameSession
            self._session = GameSession(self)
        return self._session

    # --- Lifecycle ---------------------------------------------------------------------

    async def _main(self):
        """Main initialization."""
        decky.logger.info("Decky Settings Changer starting...")
        await self.power._recompute()
        # React to power/eGPU events via udev, with a polling fallback.
        self.spawn_task(self.power.run(), "power-state-monitor")

    def spawn_task(self, coro, name: str) -> asyncio.Task:
        """Start a long-lived background task, keeping a strong reference."""
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)

        def _on_done(completed: asyncio.Task):
            self._tasks.discard(completed)
            if completed.cancelled():
                return
            error = completed.exception()
            if error is not None:
                decky.logger.error(f"Background task '{name}' crashed: {error!r}")
            else:
                decky.logger.warning(f"Background task '{name}' exited unexpectedly")

        task.add_done_callback(_on_done)
        return task

    def spawn_once(self, coro, name: str) -> asyncio.Task:
        """Start a short-lived task (normal completion is expected)."""
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)

        def _on_done(completed: asyncio.Task):
            self._tasks.discard(completed)
            if completed.cancelled():
                return
            error = completed.exception()
            if error is not None:
                decky.logger.error(f"Task '{name}' failed: {error!r}")

        task.add_done_callback(_on_done)
        return task

    async def _unload(self):
        """Cleanup when the plugin is unloaded."""
        decky.logger.info("Decky Settings Changer unloading...")
        self.running_app_id = None
        self.cloud_ref_app = None
        self.cloud_ref_profile = None
        self.cloud_ref_dir = None
        if self._tasks:
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()

    async def _uninstall(self):
        """Cleanup when the plugin is uninstalled (data is kept)."""
        decky.logger.info("Decky Settings Changer uninstalling...")
        await self._unload()

    # --- RPC: power state -----------------------------------------------------------------

    async def get_power_state(self) -> dict:
        """RPC: the current power profile."""
        return self.power._power_state_dict()

    async def refresh_power_state(self) -> dict:
        """RPC: force a recompute (e.g. called by the frontend on mount)."""
        await self.power._recompute()
        return self.power._power_state_dict()

    # --- RPC: game session ------------------------------------------------------------------

    async def on_game_launch(self, app_id: str) -> dict:
        """RPC: Steam launch event (fire-and-forget from the frontend).

        Applies the active profile's preset so the game reads it on startup.
        The frontend never awaits this call, so the Play button is never
        delayed.
        """
        return await self.session.on_launch_signal(app_id)

    async def on_game_end(self, app_id: str):
        """RPC: the running game exited (called from the frontend)."""
        await self.session.on_game_end(app_id)

    async def get_running_game(self):
        """RPC: the running game with its active profile."""
        return await self.session.get_running_game()

    async def save_current_config(self) -> dict:
        """RPC: save the running game's current config for the active profile."""
        return await self.session.save_current_config()

    async def apply_current_profile(self) -> dict:
        """RPC: apply the active profile's preset to the running game."""
        return await self.session.apply_current_profile()

    async def get_all_game_configs(self):
        """RPC: all tracked (enabled) games with their saved profiles."""
        storage_base = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "configs"
        games = []
        for app_id in sorted(self._known_game_ids()):
            if not self.is_game_enabled(app_id):
                continue
            app_id_dir = storage_base / app_id
            game_name = self.steam.get_game_name(app_id)

            profiles: dict[str, list] = {p: [] for p in constants.PROFILES}
            if app_id_dir.exists():
                for profile_type in constants.PROFILES:
                    profile_dir = app_id_dir / profile_type
                    if not profile_dir.exists():
                        continue
                    manifest = self.presets.load_manifest(profile_dir)
                    if manifest:
                        profiles[profile_type] = list(manifest.values())
                    else:
                        profiles[profile_type] = [
                            str(f) for f in profile_dir.iterdir()
                            if f.is_file() and not f.name.startswith("_")
                        ]

            games.append(
                {
                    "appId": app_id,
                    "name": game_name or f"Game {app_id}",
                    **profiles,
                }
            )
        return games

    async def delete_profile(self, app_id: str, profile: str):
        """RPC: delete a specific profile for a game."""
        if profile not in constants.PROFILES:
            decky.logger.warning(f"Unknown profile '{profile}'")
            return
        self.presets.delete_profile(app_id, profile)

    async def delete_game(self, app_id: str):
        """RPC: delete all configs for a game."""
        app_id = str(app_id)
        self.presets.delete_game(app_id)
        enabled = self._load_enabled_games()
        if app_id in enabled:
            enabled.pop(app_id, None)
            self._save_enabled_games(enabled)

    async def clear_all_presets(self) -> dict:
        """RPC: delete every saved preset for every game."""
        try:
            removed = self.presets.clear_all()
            self._enabled_games_file().unlink(missing_ok=True)
            decky.logger.info(f"Cleared all saved presets ({removed} files)")
            return {"success": True, "removed": removed}
        except Exception as e:
            decky.logger.error(f"Failed to clear saved presets: {e}")
            return {"success": False, "error": str(e)}

    # --- RPC: preferences -----------------------------------------------------------------------

    async def get_prefs(self) -> dict:
        """RPC: user preferences. The backend prefs file is the single
        source of truth — the frontend never stores them locally."""
        prefs = self._load_prefs()
        return {
            "launch_text": bool(prefs.get("launch_text", False)),
        }

    async def set_launch_text(self, enabled: bool) -> dict:
        """RPC: enable/disable the preset label on Steam's launch screen."""
        prefs = self._load_prefs()
        prefs["launch_text"] = bool(enabled)
        self._save_prefs(prefs)
        decky.logger.info(
            f"Launch-screen preset label {'enabled' if enabled else 'disabled'}"
        )
        return {"launch_text": bool(enabled)}

    def _launch_text_enabled(self) -> bool:
        """Launch-screen label toggle state (prefs file is the source of
        truth; read fresh so launches always reflect the current setting)."""
        return bool(self._load_prefs().get("launch_text", False))

    # --- Internal helpers ------------------------------------------------------------------------

    def _prefs_file(self) -> Path:
        return Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / constants.PREFS_FILE_NAME

    def _load_prefs(self) -> dict:
        try:
            path = self._prefs_file()
            if path.exists():
                with open(path, "r", errors="ignore") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except (OSError, ValueError) as e:
            decky.logger.error(f"Failed to read prefs: {e}")
        return {}

    def _save_prefs(self, data: dict):
        try:
            path = self._prefs_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w") as f:
                json.dump(data, f, indent=2)
        except OSError as e:
            decky.logger.error(f"Failed to write prefs: {e}")

    def _enabled_games_file(self) -> Path:
        return Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / constants.ENABLED_GAMES_FILE_NAME

    def _load_enabled_games(self) -> Dict[str, bool]:
        """Explicit per-game tracking flags (app_id -> enabled)."""
        try:
            path = self._enabled_games_file()
            if path.exists():
                with open(path, "r", errors="ignore") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return {str(k): bool(v) for k, v in data.items()}
        except (OSError, ValueError) as e:
            decky.logger.error(f"Failed to read enabled games: {e}")
        return {}

    def _save_enabled_games(self, data: Dict[str, bool]):
        try:
            path = self._enabled_games_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w") as f:
                json.dump(data, f, indent=2)
        except OSError as e:
            decky.logger.error(f"Failed to write enabled games: {e}")

    async def set_game_enabled(self, app_id: str, enabled: bool) -> dict:
        """RPC: opt a game in/out of preset tracking (single implementation)."""
        app_id = str(app_id)
        data = self._load_enabled_games()
        data[app_id] = bool(enabled)
        self._save_enabled_games(data)
        decky.logger.info(
            f"Game {app_id} tracking {'enabled' if enabled else 'disabled'}"
        )
        return {"appId": app_id, "enabled": bool(enabled)}

    def _game_has_presets(self, app_id: str) -> bool:
        """Whether the game already has at least one saved preset file."""
        base = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "configs" / str(app_id)
        if not base.exists():
            return False
        try:
            for profile in constants.PROFILES:
                profile_dir = base / profile
                if not profile_dir.exists():
                    continue
                if self.presets.load_manifest(profile_dir):
                    return True
                for f in profile_dir.iterdir():
                    if f.is_file() and not f.name.startswith("_"):
                        return True
        except Exception as e:
            decky.logger.error(f"Failed to check presets for {app_id}: {e}")
        return False

    def is_game_enabled(self, app_id: str) -> bool:
        """Whether the plugin may apply/save presets for this game."""
        app_id = str(app_id)
        data = self._load_enabled_games()
        if app_id in data:
            return data[app_id]
        return self._game_has_presets(app_id)

    def _known_game_ids(self) -> set:
        """All app ids we know about: explicit flags plus stored preset dirs."""
        ids = set(self._load_enabled_games().keys())
        base = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "configs"
        if base.exists():
            try:
                for d in base.iterdir():
                    if d.is_dir():
                        ids.add(d.name)
            except OSError as e:
                decky.logger.error(f"Failed to scan configs dir: {e}")
        return ids
