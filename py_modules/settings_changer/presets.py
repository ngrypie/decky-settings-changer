"""Preset storage: manifest operations, config save/restore, cloud refs.

Layout inside the plugin settings directory::

    configs/<app_id>/<profile>/<md5[:16]><ext>   saved config files
    configs/<app_id>/<profile>/_manifest.json    dest name -> original path
    configs/<app_id>/<profile>/_registry.reg     registry snapshot (optional)
    cloud_ref/<app_id>/                          pre-session config snapshot

Path helpers are synchronous (no I/O), so the async surface stays small.
"""

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional

import decky

from . import constants


class PresetStore:
    """Handles preset save/restore, manifests, and cloud references."""

    def __init__(self, plugin: "Plugin"):  # type: ignore[name-defined]
        self._plugin = plugin

    # --- Path helpers (synchronous, no I/O) -------------------------------------

    def config_dir(self, app_id: str) -> Path:
        """Storage root for one game's presets."""
        return Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "configs" / str(app_id)

    def profile_dir(self, app_id: str, profile: str) -> Path:
        """Directory where a game's preset for a profile is stored."""
        return self.config_dir(app_id) / profile

    @staticmethod
    def dest_name_for(config_path: str) -> str:
        """Stable file name for a stored config, derived from its path."""
        digest = hashlib.md5(config_path.encode()).hexdigest()[:16]
        ext = os.path.splitext(config_path)[1]
        return f"{digest}{ext}"

    # --- Manifest -----------------------------------------------------------------

    def manifest_path(self, profile_dir: Path) -> Path:
        return profile_dir / constants.MANIFEST_NAME

    def load_manifest(self, profile_dir: Path) -> Dict[str, str]:
        """Map stored file name -> original absolute config path.

        Entries that point at the plugin's own backup/temp files are dropped:
        they come from very old presets, saved back when the scanner still
        treated those files as game configs.
        """
        manifest_path = self.manifest_path(profile_dir)
        entries: Dict[str, str] = {}
        try:
            if manifest_path.exists():
                with open(manifest_path, "r", errors="ignore") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    entries = {str(k): str(v) for k, v in data.items()}
        except (OSError, ValueError) as e:
            decky.logger.error(f"Failed to read manifest {manifest_path}: {e}")
            return {}

        for dest_name, original_path in list(entries.items()):
            if self._plugin.scanner._is_plugin_artifact(original_path):
                decky.logger.info(
                    f"Ignoring stale manifest entry '{dest_name}' -> "
                    f"{original_path} (plugin artifact)"
                )
                entries.pop(dest_name)
        return entries

    def _update_manifest(
        self, profile_dir: Path, dest_name: str, original_path: str
    ):
        manifest = self.load_manifest(profile_dir)
        manifest[dest_name] = original_path
        try:
            with open(self.manifest_path(profile_dir), "w") as f:
                json.dump(manifest, f, indent=2)
        except OSError as e:
            decky.logger.error(f"Failed to write manifest for {profile_dir}: {e}")

    def update_manifest_for_paths(
        self, app_id: str, config_paths: List[str], profile: str
    ) -> int:
        """Record config paths in the manifest WITHOUT copying files.

        Used by the background scan so the next launch knows which files to
        apply presets from.  The preset files themselves are saved manually
        by the user (Save button).
        """
        profile_dir = self.profile_dir(app_id, profile)
        if not profile_dir.exists():
            return 0

        manifest = self.load_manifest(profile_dir)
        updated = 0
        for config_path in config_paths:
            dest_name = self.dest_name_for(config_path)
            if dest_name not in manifest:
                manifest[dest_name] = config_path
                updated += 1

        if updated:
            try:
                with open(self.manifest_path(profile_dir), "w") as f:
                    json.dump(manifest, f, indent=2)
                decky.logger.info(
                    f"Manifest updated for game {app_id}, profile '{profile}': "
                    f"{updated} new path(s)"
                )
            except OSError as e:
                decky.logger.error(f"Failed to write manifest for {app_id}: {e}")
        return updated

    # --- Save / restore -------------------------------------------------------------

    async def save_config(self, app_id: str, config_path: str, profile: str) -> int:
        """Copy one config file into the preset and record its path.

        Returns 1 on success, 0 if skipped.
        """
        if not config_path or not app_id:
            decky.logger.warning("save_config skipped: empty app_id or config_path")
            return 0

        profile_dir = self.profile_dir(app_id, profile)
        profile_dir.mkdir(parents=True, exist_ok=True)

        dest_name = self.dest_name_for(config_path)
        dest_file = profile_dir / dest_name
        try:
            shutil.copy2(config_path, str(dest_file))
        except OSError as e:
            decky.logger.error(f"Failed to save {config_path}: {e}")
            return 0
        self._update_manifest(profile_dir, dest_name, config_path)

        decky.logger.info(
            f"Saved config for game {app_id}, profile '{profile}': {config_path}"
        )
        return 1

    def _restore_file(self, saved_file: str, config_path: str):
        """Copy a saved file back to its original location.

        Creates a one-time backup of the current file, then copies content
        with a fresh mtime: preserving the saved file's old timestamp would
        make Steam Cloud treat the local file as stale and download its own
        copy over it.
        """
        parent = os.path.dirname(config_path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)

        backup_path = config_path + constants.BACKUP_SUFFIX
        if os.path.exists(config_path) and not os.path.exists(backup_path):
            shutil.copy2(config_path, backup_path)

        shutil.copyfile(saved_file, config_path)
        try:
            os.utime(config_path, None)
        except OSError as e:
            decky.logger.warning(f"Could not update mtime for {config_path}: {e}")

    @staticmethod
    def _file_md5(path: str) -> Optional[str]:
        try:
            with open(path, "rb") as handle:
                return hashlib.md5(handle.read()).hexdigest()
        except OSError:
            return None

    def apply_profile(
        self, app_id: str, profile: str, skip_scan: bool = False
    ) -> List[dict]:
        """Restore every file saved for a game's preset.

        Returns per-file apply results (see plugin._build_analysis consumers):
        {"dest", "status": applied|missing|error, "changed", ...}.
        When skip_scan is True, legacy presets without a manifest are skipped
        (they would need a filesystem scan) — the caller should schedule a
        background scan so the next launch is manifest-based.
        """
        results: List[dict] = []
        profile_dir = self.profile_dir(app_id, profile)
        if not profile_dir.exists():
            decky.logger.warning(
                f"No saved preset for game {app_id}, profile '{profile}'"
            )
            return results

        manifest = self.load_manifest(profile_dir)
        if manifest:
            for dest_name, original_path in manifest.items():
                saved_file = profile_dir / dest_name
                if not saved_file.exists():
                    results.append(
                        {"dest": original_path, "status": "missing", "changed": False}
                    )
                    continue
                try:
                    before = self._file_md5(original_path)
                    source = self._file_md5(str(saved_file))
                    self._restore_file(str(saved_file), original_path)
                    after = self._file_md5(original_path)
                    results.append(
                        {
                            "dest": original_path,
                            "status": "applied",
                            "changed": before != after,
                            "source_md5": source,
                            "before_md5": before,
                            "after_md5": after,
                        }
                    )
                except Exception as e:
                    decky.logger.error(f"Failed to restore {original_path}: {e}")
                    results.append(
                        {
                            "dest": original_path,
                            "status": "error",
                            "changed": False,
                            "error": str(e),
                        }
                    )
        elif not skip_scan:
            # Legacy presets (saved before manifests): match by hash.
            game_path = self._plugin.steam.get_game_install_path(app_id)
            if game_path:
                for config_path in self._plugin.scanner._find_config_files_sync(
                    game_path, app_id
                ):
                    if self._restore_legacy_file(profile_dir, config_path):
                        results.append(
                            {"dest": config_path, "status": "applied", "changed": True}
                        )

        return results

    def _restore_legacy_file(self, profile_dir: Path, config_path: str) -> bool:
        """Restore one config by hash matching (legacy, manifest-less presets)."""
        dest_name = self.dest_name_for(config_path)
        saved_file = profile_dir / dest_name
        if saved_file.exists():
            self._restore_file(str(saved_file), config_path)
            decky.logger.info(f"Restored legacy config: {saved_file} -> {config_path}")
            return True
        return False

    # --- Cloud reference ---------------------------------------------------------------

    def _cloud_ref_dir(self, app_id: str) -> Path:
        return Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / constants.CLOUD_REF_DIR_NAME / str(app_id)

    def capture_cloud_ref(self, app_id: str, profile: str) -> int:
        """Snapshot the config files as they are at session start.

        The snapshot is taken BEFORE the plugin writes anything, so on game
        exit the machine returns to the state the user left it in.  The
        in-memory marker (app, profile, dir) prevents re-capturing after we
        have already applied.
        """
        p = self._plugin
        if p.cloud_ref_app == app_id and p.cloud_ref_dir:
            return 0
        manifest = self.load_manifest(self.profile_dir(app_id, profile))
        ref_dir = self._cloud_ref_dir(app_id)
        shutil.rmtree(ref_dir, ignore_errors=True)
        ref_dir.mkdir(parents=True, exist_ok=True)
        captured = 0
        for dest_name, original_path in manifest.items():
            if os.path.exists(original_path):
                try:
                    shutil.copy2(original_path, str(ref_dir / dest_name))
                    captured += 1
                except OSError as e:
                    decky.logger.error(f"Cloud-ref capture failed for {original_path}: {e}")
        p.cloud_ref_app = app_id
        p.cloud_ref_profile = profile
        p.cloud_ref_dir = str(ref_dir)
        decky.logger.info(f"Captured pre-session reference for {app_id}: {captured} file(s)")
        return captured

    def restore_cloud_ref(self, app_id: str) -> int:
        """Put the captured pre-session files back (bytes and mtime)."""
        p = self._plugin
        if p.cloud_ref_app != app_id or not p.cloud_ref_dir:
            return 0
        ref_dir = Path(p.cloud_ref_dir)
        profile = p.cloud_ref_profile or p.current_profile
        manifest = self.load_manifest(self.profile_dir(app_id, profile))
        restored = 0
        for dest_name, original_path in manifest.items():
            ref_file = ref_dir / dest_name
            if ref_file.exists():
                try:
                    shutil.copy2(str(ref_file), original_path)
                    restored += 1
                except OSError as e:
                    decky.logger.error(f"Cloud-ref restore failed for {original_path}: {e}")
        p.cloud_ref_app = None
        p.cloud_ref_profile = None
        p.cloud_ref_dir = None
        return restored

    def clear_cloud_ref(self):
        p = self._plugin
        p.cloud_ref_app = None
        p.cloud_ref_profile = None
        p.cloud_ref_dir = None

    # --- Deletion -----------------------------------------------------------------------

    def delete_profile(self, app_id: str, profile: str):
        """Delete one profile's preset directory for a game."""
        profile_dir = self.profile_dir(app_id, profile)
        if profile_dir.exists():
            shutil.rmtree(str(profile_dir))
            decky.logger.info(f"Deleted profile '{profile}' for game {app_id}")

    def delete_game(self, app_id: str):
        """Delete all presets and the pre-session reference for a game."""
        app_id = str(app_id)
        storage_base = self.config_dir(app_id)
        if storage_base.exists():
            shutil.rmtree(str(storage_base))
            decky.logger.info(f"Deleted all presets for game {app_id}")
        ref_dir = self._cloud_ref_dir(app_id)
        shutil.rmtree(ref_dir, ignore_errors=True)

    def clear_all(self) -> int:
        """Delete every saved preset for every game. Returns removed file count."""
        base = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "configs"
        ref_base = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / constants.CLOUD_REF_DIR_NAME
        removed = 0
        for d in (base, ref_base):
            if d.exists():
                removed += sum(1 for p in d.rglob("*") if p.is_file())
                shutil.rmtree(d)
        return removed
