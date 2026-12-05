# Decky Settings Changer

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin for the SteamOS Devices that automatically switches a game's configuration files between saved presets based on the current **power profile** — Battery, AC, or eGPU — without delaying game launch.

Play on battery with low/medium settings, docked with high settings, on an eGPU with ultra — the right config is in place before the game's engine boots, and your own settings are restored when the game exits.

## Features

- **Three power profiles** — `battery`, `ac`, `egpu`. The profile is computed live: eGPU connected → `egpu`, plugged in → `ac`, otherwise `battery`.
- **Config file presets** — per game and per profile. Configs are discovered automatically (known paths for popular titles + a generic heuristic scanner over the game folder and the Proton prefix).
- **Registry presets** — game-specific sections of the Proton `user.reg` are snapshotted and restored automatically, so registry-stored graphics settings follow the profile too.
- **Safe by design** — before any preset is applied, the game's current configs are snapshotted and restored when the game exits, so Steam Cloud sync and your own settings are never clobbered.
- **eGPU detection** — composite strategy: `all-ways-egpu` bus IDs, PCI GPU count, EGPU-Buddy methods (NVIDIA via `lspci`, AMD/Intel via the `egpu-detect` helper), plus a generic on-bus scan fallback.
- **Optional launch-screen indicator** — injects a small label into the game launch screen showing which settings template will be used (off by default).
- **Full UI** — per-game tracking toggle, save/apply buttons, a list of configured games with per-profile file counts, and per-preset / per-game / global delete actions.

## How it works

1. **Power monitoring** — the backend watches `/sys/class/power_supply` for the AC state and runs a composite eGPU detector. Changes arrive through `udevadm monitor` (power_supply / pci / drm subsystems) with debouncing; polling is used as a fallback.
2. **Launch** — the frontend subscribes to Steam events (`GameActionTaskChange` at `SynchronizingCloud`/`CreatingProcess`, `GameActionStart`, `AppLifetimeNotifications`) and forwards them to the backend without awaiting. The backend session state machine deduplicates signals, snapshots the current configs, and applies the active profile's preset from its manifest in milliseconds.
4. **Exit** — when the game ends (event or stale-session detection), the pre-session configs are restored.

## Installation

### From Decky Loader

Install via the Decky Loader plugin store (or drop the release `.zip` into the Decky plugin installer).

### From source

```bash
git clone https://github.com/ngrypie/decky-settings-changer.git
cd decky-settings-changer
npm ci
npm run build
```

Then copy `main.py`, `plugin.json`, `package.json`, `py_modules/` and `dist/` into a plugin folder under `/home/deck/homebrew/plugins/` (e.g. `/home/deck/homebrew/plugins/SettingsChanger/`) and restart Decky Loader.

> **Note:** `package.json` must be present in the installed plugin folder. Decky Loader 4.x reads it to decide how to load the frontend bundle — without `"type": "module"` the ESM bundle is evaluated as legacy code and the plugin fails with `Unexpected token 'export'`.

## Usage

1. Launch a game and enable **Track this game** in the plugin panel.
2. Tune the game's graphics settings the way you like them for the current power profile, then press **Save settings**. Repeat for each profile (battery / AC / eGPU) with the corresponding power state.
3. Done — from now on the right preset is applied automatically on launch and whenever the power state changes.

Notes:

- Config files are saved **manually** (the Save button); only the paths are recorded automatically by a background scan. Registry settings are snapshotted automatically.
- The **Games** tab lists every tracked game with the number of files saved per profile; presets can be deleted individually or all at once.
- The **Settings** tab contains the launch-screen indicator toggle and the global "delete all presets" action.

## Known config paths

A built-in map covers the config locations of several popular titles (Cyberpunk 2077, Elden Ring, Baldur's Gate 3, Red Dead Redemption 2, Hogwarts Legacy, God of War, Monster Hunter World, Sekiro, Kingdom Come: Deliverance). For everything else, a generic scanner looks for settings-like files (extension + content/name keywords) in the game folder, the Proton prefix (`AppData`, `Documents`, `Saved Games`) and native `~/.config` / `~/.local/share`.

## Project structure

```
main.py                  # Decky plugin entry point
plugin.json              # Decky plugin manifest
package.json             # npm manifest; "type": "module" tells Decky Loader 4.x that the frontend bundle is ESM
src/index.tsx            # Frontend (React + @decky/ui)
py_modules/settings_changer/
  plugin.py              # Plugin facade, RPC surface, prefs & enabled-games storage
  power.py               # AC detection, profile computation, udev/polling monitor
  egpu.py                # eGPU detection strategies (all-ways-egpu, EGPU-Buddy, PCI)
  session.py             # Game session lifecycle: launch / runtime switch / exit
  presets.py             # Preset storage, manifests, pre-session (cloud) refs
  registry.py            # Proton user.reg snapshot/restore
  scanner.py             # Config file discovery
  steam.py               # Steam paths, game names, running-app detection
  constants.py           # Shared constants (profiles, paths, keywords)
dist/                    # Built frontend (generated)
docs/                    # Screenshots
```

## Development

```bash
npm install        # install dependencies
npm run build      # build the frontend bundle into dist/
```

### Building a release

```bash
scripts/build_release.sh
```

Installs dependencies, builds the frontend and produces `decky-settings-changer-<version>.zip` — the installable plugin package (`plugin.json`, `package.json`, `main.py`, `py_modules/`, `dist/`). Publish it as a GitHub release asset.

The backend is plain Python (Decky API v1, no third-party dependencies); the frontend is TypeScript + React built with `@decky/rollup`.

## License

[MIT](LICENSE)
