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
import hashlib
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
            await self._emit_game_state()
            return {
                "restoredCount": 0,
                "profile": self._plugin.current_profile,
                "appId": app_id,
            }

        # Snapshot the config as the user left it, BEFORE any of our writes.
        self._plugin.presets.capture_cloud_ref(app_id, self._plugin.current_profile)
        self.session_started = True

        # Apply presets WITHOUT filesystem scanning (manifest only — instant).
        restored, files = await self._apply_with_registry(
            app_id, self._plugin.current_profile, skip_scan=True
        )

        # Schedule a background scan so the NEXT launch is fully
        # manifest-based and doesn't need to scan at all.
        self._plugin.spawn_task(self._background_scan(app_id), "config-scan")

        await self._emit_applied(
            app_id, self._plugin.current_profile, restored, "launch", files
        )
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
            restored, files = await self._apply_with_registry(
                app_id, self._plugin.current_profile, skip_scan=True
            )
            await self._emit_applied(
                app_id, self._plugin.current_profile, restored, "power-change", files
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
        self.active_app = None
        self._plugin._notified_app = None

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
        restored, files = await self._apply_with_registry(
            game_id, self._plugin.current_profile, skip_scan=False
        )
        analysis = await self._build_analysis(
            game_id, self._plugin.current_profile, "manual", files
        )
        await self._plugin._emit_analysis(analysis)
        return {
            "success": restored > 0,
            "restoredCount": restored,
            "profile": self._plugin.current_profile,
            "appId": game_id,
            "error": None if restored > 0 else "No saved preset for this profile",
        }

    # --- Analysis ------------------------------------------------------------------------------

    async def _emit_applied(
        self, app_id: str, profile: str, restored: int, stage: str, files: list
    ):
        """Notify the frontend that a preset was applied (throttled per session)."""
        try:
            p = self._plugin
            if p._notified_app == app_id:
                return
            loop = asyncio.get_running_loop()
            now = loop.time()
            if p._last_notice is not None and now - p._last_notice < 3.0:
                return
            p._last_notice = now
            p._notified_app = app_id
            analysis = await self._build_analysis(app_id, profile, stage, files)
            await p._emit_analysis(analysis)
        except Exception as e:
            decky.logger.error(f"Failed to emit apply analysis: {e}")

    async def _build_analysis(
        self,
        app_id: str,
        profile: str,
        source: str,
        files: list,
    ) -> dict:
        """Turn per-file apply results into a short on-device verdict."""
        total = len(files)
        changed = sum(1 for f in files if f.get("changed"))
        failed = [f for f in files if f.get("status") == "error"]
        missing = [f for f in files if f.get("status") == "missing"]

        if not files:
            verdict_code = "verdict_no_preset"
            verdict_args = {"profile": profile.upper()}
        elif failed:
            verdict_code = "verdict_write_error"
            verdict_args = {"failed": len(failed), "total": total}
        elif all(f.get("status") == "missing" for f in files):
            verdict_code = "verdict_files_missing"
            verdict_args = {}
        elif changed:
            verdict_code = "verdict_applied"
            verdict_args = {}
        elif all(
            f.get("source_md5") and f.get("source_md5") == f.get("before_md5")
            for f in files
        ):
            verdict_code = "verdict_already"
            verdict_args = {}
        else:
            verdict_code = "verdict_not_applied"
            verdict_args = {}

        diagnosis = await asyncio.to_thread(self._preset_diagnosis, app_id)
        return {
            "appId": app_id,
            "profile": profile,
            "source": source,
            "verdict_code": verdict_code,
            "verdict_args": verdict_args,
            "diagnosis_code": diagnosis["code"],
            "diagnosis_args": diagnosis["args"],
            "total": total,
            "failed": len(failed),
            "missing": sum(1 for f in files if f.get("status") == "missing"),
            "files": files,
            "ts": time.time(),
        }

    def _preset_diagnosis(self, app_id: str) -> dict:
        """Machine-readable diagnosis of whether the presets differ.

        Synchronous on purpose: it reads files and is only ever called via
        asyncio.to_thread.
        """
        if not app_id:
            return {"code": "", "args": {}}
        digests: dict[str, str] = {}
        for prof in constants.PROFILES:
            profile_dir = self._plugin.presets.profile_dir(app_id, prof)
            if not profile_dir.exists():
                continue
            manifest = self._plugin.presets.load_manifest(profile_dir)
            if not manifest:
                continue
            items = []
            for dest_name, original_path in manifest.items():
                saved_file = profile_dir / dest_name
                h = (
                    self._plugin.presets._file_md5(str(saved_file)) or "none"
                    if saved_file.exists()
                    else "missing"
                )
                items.append(f"{original_path}:{h}")
            digests[prof] = hashlib.md5("|".join(sorted(items)).encode()).hexdigest()

        if not digests:
            return {"code": "diagnosis_none", "args": {}}
        uniq = set(digests.values())
        names = "/".join(p.upper() for p in digests)
        if len(digests) >= 2 and len(uniq) == 1:
            sample_dir = self._plugin.presets.profile_dir(
                app_id, self._plugin.current_profile
            )
            if not sample_dir.exists():
                sample_dir = self._plugin.presets.profile_dir(app_id, list(digests)[0])
            sample = [
                p.rsplit("/", 1)[-1] for p in list(self._plugin.presets.load_manifest(sample_dir).values())[:6]
            ]
            return {
                "code": "diagnosis_identical",
                "args": {"names": names, "files": ", ".join(sample)},
            }
        if len(digests) == 1:
            only = list(digests)[0].upper()
            return {"code": "diagnosis_only_one", "args": {"only": only}}
        return {"code": "diagnosis_differ", "args": {"names": names}}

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
