"""Game session lifecycle: launch flow, runtime profile switching, game end.

Launch design (no launch lag, no wrapper):

* The frontend forwards Steam's launch events (game action task / game
  action start) to the `on_game_launch` RPC *fire-and-forget* — the Play
  button is never delayed.
* The apply itself is manifest-based (no filesystem scan), so it finishes in
  milliseconds; the game reads its config only once its engine has booted,
  which is far later.  Steam Cloud sync already completed by the time the
  process is created, so our write wins.
* Signals are deduplicated by session state, not by a time window: the
  first launch signal starts the session, later signals for the same app are
  idempotent, and a new app's signal ends the stale previous session.
"""

import asyncio
import time
from typing import Optional

import decky

from . import constants


class GameSession:
    """Owns the per-game session state machine and the launch flow."""

    def __init__(self, plugin: "Plugin"):  # type: ignore[name-defined]
        self._plugin = plugin
        self.active_app: Optional[str] = None
        self.session_started: bool = False
        self._session_start: Optional[float] = None

    # A session younger than this cannot be "stale": Steam fires duplicate
    # launch signals (action start + task change) within milliseconds, and
    # the game process does not exist yet at that point.  A genuine
    # relaunch (after a crash/kill) only arrives seconds to minutes later.
    FRESH_SESSION_SECONDS = 10.0

    # --- Running game detection ---------------------------------------------------

    def ensure_running_game(self) -> Optional[str]:
        """Return the running game id, detecting it from /proc."""
        detected = self._plugin.steam._detect_running_steam_app()
        if detected != self._plugin.running_app_id:
            decky.logger.info(f"Running game detected as: {detected}")
        self._plugin.running_app_id = detected
        return detected

    async def check_stale(self):
        """Reset the session if the game process is gone but no end event came."""
        if not self.session_started:
            return
        if (
            self._session_start is not None
            and time.monotonic() - self._session_start < self.FRESH_SESSION_SECONDS
        ):
            return
        detected = self._plugin.steam._detect_running_steam_app()
        if detected is None:
            decky.logger.info(
                f"Session for {self.active_app} is stale (no game process), resetting"
            )
            await self._end_session(self.active_app)

    # --- Launch flow ------------------------------------------------------------------

    async def on_launch_signal(self, app_id: str) -> dict:
        """Entry point for Steam launch events. Idempotent per session."""
        app_id = str(app_id)
        decky.logger.info(f"Launch signal for {app_id} (profile: {self._plugin.current_profile})")

        # A launch for a different app means the previous game exited without
        # sending an end event: finish its session first (restores its
        # pre-session config).
        if self.active_app and self.active_app != app_id:
            await self._end_session(self.active_app)

        # Same app, but the process is gone (killed/crashed without an end
        # event): reset the stale session so this launch gets a fresh apply
        # and a fresh launch_screen_info emission.
        await self.check_stale()

        # Dedup by session state (not by time window): a quick relaunch right
        # after a proper end event always gets a fresh apply.
        if self.active_app == app_id and self.session_started:
            decky.logger.info(f"Launch signal for {app_id} ignored (session already started)")
            return {
                "restoredCount": 0,
                "profile": self._plugin.current_profile,
                "appId": app_id,
            }

        # Make sure the profile is up to date before choosing a preset.
        await self._plugin.power._recompute()

        self.active_app = app_id
        self._plugin.running_app_id = app_id

        if not self._plugin.is_game_enabled(app_id):
            decky.logger.info(f"Game {app_id} is not tracked — skipping preset apply")
            await self._emit_launch_info(app_id, enabled=False)
            await self._emit_game_state()
            return {
                "restoredCount": 0,
                "profile": self._plugin.current_profile,
                "appId": app_id,
            }

        # Snapshot the config as the user left it, BEFORE any of our writes.
        self._plugin.presets.capture_cloud_ref(app_id, self._plugin.current_profile)
        self.session_started = True
        self._session_start = time.monotonic()

        # Apply presets WITHOUT filesystem scanning (manifest only — instant).
        restored, _files = await self._apply_with_registry(
            app_id, self._plugin.current_profile, skip_scan=True
        )

        # Schedule a background scan so the NEXT launch is fully
        # manifest-based and doesn't need to scan at all.
        self._plugin.spawn_once(self._background_scan(app_id), "config-scan")

        await self._emit_launch_info(app_id, enabled=True)
        await self._emit_game_state()
        return {
            "restoredCount": restored,
            "profile": self._plugin.current_profile,
            "appId": app_id,
        }

    async def _apply_with_registry(
        self, app_id: str, profile: str, skip_scan: bool
    ) -> tuple[int, list]:
        """Apply a profile's file preset and registry snapshot.

        Returns (restored_count, per_file_results).  The heavy file work runs
        in a worker thread.
        """
        files = await asyncio.to_thread(
            self._plugin.presets.apply_profile, app_id, profile, skip_scan
        )
        restored = sum(1 for f in files if f.get("status") == "applied")
        try:
            reg_restored = await self._plugin.registry.restore_snapshot(app_id, profile)
            if reg_restored:
                reg_path = self._plugin.registry._get_user_reg_path(app_id)
                restored += reg_restored
                files.append(
                    {
                        "dest": f"{reg_path} ({reg_restored} key(s))",
                        "status": "applied",
                        "changed": True,
                    }
                )
        except Exception as e:
            decky.logger.error(f"Failed to restore registry for {app_id}: {e}")
        return restored, files

    async def _background_scan(self, app_id: str) -> None:
        """Background scan: record config paths in each profile's manifest.

        Called asynchronously after game launch so it never blocks the Play
        button.  Only PATHS are recorded — preset FILES are saved manually by
        the user via the Save button (registry settings are the exception:
        they are snapshotted automatically).
        """
        try:
            game_path = self._plugin.steam.get_game_install_path(app_id)
            if not game_path:
                return

            config_files = await self._plugin.scanner.find_config_files(game_path, app_id)
            if not config_files:
                return

            for profile in constants.PROFILES:
                self._plugin.presets.update_manifest_for_paths(app_id, config_files, profile)

            # Auto-save registry settings for the active profile.
            name = self._plugin.steam.get_game_name(app_id)
            try:
                await self._plugin.registry.save_snapshot(
                    app_id, self._plugin.current_profile, name
                )
            except Exception as e:
                decky.logger.error(f"Background registry save failed: {e}")
        except Exception as e:
            decky.logger.error(f"Background scan failed for {app_id}: {e}")

    # --- Runtime profile switching -------------------------------------------------------

    async def apply_to_running_game(self):
        """Apply the current profile's preset to the running game (power change)."""
        app_id = self._plugin.running_app_id
        if not app_id:
            return
        try:
            decky.logger.info(
                f"Applying preset for game {app_id}, profile: {self._plugin.current_profile}"
            )
            await self._apply_with_registry(
                app_id, self._plugin.current_profile, skip_scan=True
            )
        except Exception as e:
            decky.logger.error(f"Error switching config for game {app_id}: {e}")

    # --- Game end ---------------------------------------------------------------------------

    async def on_game_end(self, app_id: str):
        """Handle the game end event (called from the frontend)."""
        app_id = str(app_id)
        if self.active_app != app_id:
            decky.logger.info(
                f"Game end for {app_id} ignored (session is for {self.active_app!r})"
            )
            return
        await self._end_session(app_id)

    async def _end_session(self, app_id: str):
        """Restore the pre-session config after the game exits."""
        decky.logger.info(f"Game ended: {app_id}")
        self.session_started = False
        self._session_start = None
        self.active_app = None

        try:
            restored = self._plugin.presets.restore_cloud_ref(app_id)
            if restored:
                decky.logger.info(
                    f"Restored {restored} pre-session file(s) after {app_id} exited"
                )
        except Exception as e:
            decky.logger.error(f"Error restoring pre-session config on game end: {e}")
        finally:
            self._plugin.running_app_id = None
            await self._emit_game_state()

    # --- RPC entry points ---------------------------------------------------------------------

    async def get_running_game(self) -> Optional[dict]:
        """Get the running game with its active profile."""
        self.ensure_running_game()
        app_id = self._plugin.running_app_id
        if not app_id:
            return None
        name = self._plugin.steam.get_game_name(app_id)
        return {
            "appId": app_id,
            "name": name or f"Game {app_id}",
            "profile": self._plugin.current_profile,
            "enabled": self._plugin.is_game_enabled(app_id),
        }

    async def save_current_config(self) -> dict:
        """Save the running game's current config for the active profile."""
        app_id = self.ensure_running_game()
        if not app_id:
            return {"success": False, "error": "No game is running"}

        # Saving presets implies the game should be tracked from now on.
        await self._plugin.set_game_enabled(app_id, True)

        name = self._plugin.steam.get_game_name(app_id)
        game_path = self._plugin.steam.get_game_install_path(app_id)
        config_files = await self._plugin.scanner.find_config_files(game_path, app_id) if game_path else []

        saved = 0
        errors: list[str] = []
        for config_path in config_files:
            try:
                saved += await self._plugin.presets.save_config(
                    app_id, config_path, self._plugin.current_profile
                )
            except Exception as e:
                decky.logger.error(f"Failed to save {config_path}: {e}", exc_info=True)
                errors.append(f"{config_path}: {e}")

        try:
            saved += await self._plugin.registry.save_snapshot(
                app_id, self._plugin.current_profile, name
            )
        except Exception as e:
            decky.logger.error(f"Failed to save registry: {e}", exc_info=True)
            errors.append(f"registry: {e}")

        decky.logger.info(
            f"Manual save: {saved} item(s) for {app_id}, "
            f"profile '{self._plugin.current_profile}'"
        )
        result = {
            "success": saved > 0,
            "savedCount": saved,
            "totalCount": len(config_files),
            "profile": self._plugin.current_profile,
            "appId": app_id,
            "name": name or f"Game {app_id}",
        }
        if saved == 0 and not config_files:
            result["error"] = "No config files found"
        elif saved == 0:
            result["error"] = errors[0] if errors else "Failed to save any config file"
        return result

    async def apply_current_profile(self) -> dict:
        """Apply the active profile's preset to the running game (manual)."""
        game_id = self.ensure_running_game()
        if not game_id:
            return {
                "success": False,
                "restoredCount": 0,
                "error": "No game is running",
            }
        restored, _files = await self._apply_with_registry(
            game_id, self._plugin.current_profile, skip_scan=False
        )
        return {
            "success": restored > 0,
            "restoredCount": restored,
            "profile": self._plugin.current_profile,
            "appId": game_id,
            "error": None if restored > 0 else "No saved preset for this profile",
        }

    # --- Launch screen info emission ---------------------------------------------------------------

    async def _emit_launch_info(self, app_id: str, enabled: bool):
        """Push the launch-screen label info to the frontend.

        `enabled` mirrors the tracking state: the label only makes sense when
        the plugin actually manages the game's presets, so untracked launches
        tell the frontend to stay quiet.  `launch_text` carries the current
        toggle state so the frontend gate is authoritative (backend prefs are
        the single source of truth).
        """
        try:
            await decky.emit(
                "launch_screen_info",
                {
                    "appId": app_id,
                    "profile": self._plugin.current_profile,
                    "enabled": bool(enabled),
                    "launch_text": self._plugin._launch_text_enabled(),
                    "ts": time.time(),
                },
            )
        except Exception as e:
            decky.logger.error(f"Failed to emit launch_screen_info: {e}")

    # --- Game state emission ---------------------------------------------------------------------

    async def _emit_game_state(self):
        """Push the running-game state to the frontend."""
        try:
            app_id = self._plugin.running_app_id
            info = None
            if app_id:
                name = self._plugin.steam.get_game_name(app_id)
                info = {
                    "appId": app_id,
                    "name": name or f"Game {app_id}",
                    "profile": self._plugin.current_profile,
                    "enabled": self._plugin.is_game_enabled(app_id),
                }
            await decky.emit("game_state_changed", info)
        except Exception as e:
            decky.logger.error(f"Error emitting game state: {e}")
