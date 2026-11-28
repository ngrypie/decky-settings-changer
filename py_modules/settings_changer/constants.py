"""Shared constants for Decky Settings Changer.

All class-level dictionaries, regex patterns, and file lists live here so
that other modules can reference them without importing the Plugin class.
"""

import re

# The three power profiles.  This tuple is the single source of truth for
# profile names; do not hard-code the literals elsewhere.
PROFILES = ("battery", "ac", "egpu")
PROFILE_BATTERY = "battery"
PROFILE_AC = "ac"
PROFILE_EGPU = "egpu"

# File names reserved for the plugin's own artifacts.
MANIFEST_NAME = "_manifest.json"
REG_SNAPSHOT_NAME = "_registry.reg"
CLOUD_REF_DIR_NAME = "cloud_ref"
PREFS_FILE_NAME = "prefs.json"
ENABLED_GAMES_FILE_NAME = "enabled_games.json"

# Our own backup/temp artefacts — must never be picked up as game configs.
BACKUP_SUFFIX = ".settingschanger_backup"       # config file backup
REG_BACKUP_SUFFIX = ".settingschanger.bak"      # user.reg backup
TMP_SUFFIX = ".settingschanger.tmp"             # atomic-write temp file
# Generic "backup" marker: third-party tools (e.g. an older plugin version)
# leave behind files like options.json.autopilot_backup — those are copies,
# not live configs, and must not enter a preset.
CONFIG_SKIP_FILE_MARKERS = (
    BACKUP_SUFFIX,
    REG_BACKUP_SUFFIX,
    TMP_SUFFIX,
    "backup",
)

# Known config file locations, keyed by Steam AppID.
# Paths are RELATIVE TO THE GAME INSTALL ROOT
# (steamapps/common/<installdir>), i.e. they must NOT start with the
# game folder name — that folder is already part of the install path.
GAME_CONFIG_PATHS: dict[str, list[str]] = {
    # Cyberpunk 2077
    "1091500": [
        "bin/x64/cyberpunk.settings_v0.json",
        "bin/x64/cyberpunk.settings_v1.json",
    ],
    # Elden Ring
    "1245610": ["SGPCUserSettings.json"],
    # Baldur's Gate 3
    "1086940": ["LocalSaveData/PlayerSettings.json"],
    # Red Dead Redemption 2
    "1174180": ["Settings/PC_v1.0.cfg"],
    # Hogwarts Legacy
    "990050": ["LocalSaveData/PlayerSettings.json"],
    # God of War (2018)
    "1593500": ["SGPCUserSettings.json"],
    # Monster Hunter World
    "582010": ["config.ini"],
    # Sekiro
    "814380": ["SGPCUserSettings.json"],
    # Kingdom Come: Deliverance
    "379430": ["system.cfg"],
}

# File extensions that look like game settings.
CONFIG_EXTENSIONS = (
    ".json",
    ".ini",
    ".cfg",
    ".xml",
    ".yaml",
    ".yml",
    ".toml",
    ".settings",
    ".config",
)

# Keywords searched inside file content to decide whether a file is a config.
CONFIG_CONTENT_KEYWORDS = (
    "resolution",
    "quality",
    "graphics",
    "settings",
    "volume",
    "vsync",
    "fullscreen",
    "texture",
    "shadow",
    "antialias",
    "refresh",
    "render",
    "framerate",
    "upscale",
)

# Keywords searched in file names.  These are intentionally generic — no
# specific game, publisher or engine is referenced here.
CONFIG_NAME_KEYWORDS = (
    "settings",
    "options",
    "config",
    "graphics",
    "preferences",
    "profile",
)

# Directories to skip during scanning.
CONFIG_SKIP_DIR_NAMES = frozenset({
    ".git",
    "__pycache__",
    "microsoft",
    "windows",
    "temp",
    "tmp",
    "cache",
    "caches",
    "crashdumps",
    "nvidia",
    "nv",
    "amd",
    "intel",
    "google",
    "mozilla",
    "chromium",
    "packages",
    "d3d12",
    "dxvk",
    "shadercache",
    "backups",
    "screenshots",
    "videos",
    "music",
    "pictures",
    "desktop",
    "downloads",
    "saves",
    "savedata",
    "savegames",
    "logs",
})

# Maximum file size for a config to be considered (2 MiB).
CONFIG_MAX_FILE_SIZE = 2 * 1024 * 1024

# Proton prefix directories to scan for config files.
PROTON_PREFIX_CONFIG_DIRS = (
    "drive_c/users/steamuser/AppData/Local",
    "drive_c/users/steamuser/AppData/Roaming",
    "drive_c/users/steamuser/AppData/LocalLow",
    "drive_c/users/steamuser/Documents",
    "drive_c/users/steamuser/Saved Games",
)

# Native Linux config directories to scan.
NATIVE_CONFIG_DIRS = (
    "~/.config",
    "~/.local/share",
)

# --- Windows registry (Wine/Proton user.reg) --------------------------------

# A Wine .reg key header is a line like "[Software\\Foo] 1700000000" (the
# trailing value is the key's last-write timestamp). The key path itself may
# contain ']', so the closing bracket is matched greedily.
REG_SECTION_RE = re.compile(r"^\[(.*)\](.*)$")

# Stopwords used when matching registry keys to game names.
REG_MATCH_STOPWORDS = frozenset({
    "the",
    "of",
    "and",
    "a",
    "an",
    "edition",
    "remaster",
    "remastered",
    "definitive",
    "game",
    "games",
    "app",
    "software",
    "studio",
    "studios",
    "entertainment",
    "interactive",
    "inc",
    "ltd",
    "llc",
    "corp",
    "gmbh",
    "publishing",
    "publisher",
})

# Minimum token length for a registry match token (short tokens are too noisy).
REG_MATCH_MIN_TOKEN_LEN = 3

# Top-level registry keys to skip when matching.
REG_SKIP_TOP_LEVEL = frozenset({
    "wine",
    "classes",
    "microsoft",
    "valve",
    "wow6432node",
    "steam",
    "overlay",
})

# --- eGPU detection ----------------------------------------------------------

# Files that list eGPU bus IDs configured by all-ways-egpu.
EGPU_BUS_IDS_FILES = (
    "~/.config/all-ways-egpu/egpu-bus-ids",
    "/home/deck/.config/all-ways-egpu/egpu-bus-ids",
    "/usr/share/all-ways-egpu/egpu-bus-ids",
)

# PCI device class prefixes that indicate a GPU.
PCI_GPU_CLASS_PREFIXES = ("0x0300", "0x0302", "0x0380")

# PCI class code for a display controller, used by the egpu-detect helper.
EGPU_DETECT_PATH = "/usr/local/sbin/egpu-detect"

# --- Power monitoring ---------------------------------------------------------

# Fallback polling interval when udev events are unavailable.
POWER_POLL_INTERVAL_S = 15.0
# Debounce window for bursts of udev events.
POWER_EVENT_DEBOUNCE_S = 0.8
