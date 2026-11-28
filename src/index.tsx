import {
  PanelSection,
  PanelSectionRow,
  ButtonItem,
  staticClasses,
  Tabs,
  ConfirmModal,
  showModal,
  ToggleField,
} from "@decky/ui";
import {
  callable,
  definePlugin,
  addEventListener,
  removeEventListener,
  toaster,
} from "@decky/api";
import {
  useState,
  useEffect,
  useLayoutEffect,
  useRef,
  Fragment,
} from "react";
import { BsGpuCard } from "react-icons/bs";

// ---------------------------------------------------------------------------
// SteamClient (typed once; no monkeypatching — pure event subscriptions only)
// ---------------------------------------------------------------------------

interface SteamSubscription {
  unregister(): void;
}

interface SteamAppsClient {
  RegisterForGameActionStart(
    cb: (gameActionId: number, appId: string, action: string) => void
  ): SteamSubscription;
  RegisterForGameActionTaskChange(
    cb: (
      gameActionId: number,
      appId: string,
      action: string,
      requestedAction: string
    ) => void
  ): SteamSubscription;
}

interface SteamGameSessionsClient {
  RegisterForAppLifetimeNotifications(
    cb: (notification: { unAppID: number; bRunning: boolean }) => void
  ): SteamSubscription;
}

interface SteamClient {
  Apps: SteamAppsClient;
  GameSessions: SteamGameSessionsClient;
}

// The only place the global is cast; everywhere below uses the typed view.
const SteamClient: SteamClient = (
  globalThis as unknown as { SteamClient: SteamClient }
).SteamClient;

// ---------------------------------------------------------------------------
// Types (mirror the backend RPC surface)
// ---------------------------------------------------------------------------

type Profile = "battery" | "ac" | "egpu";
const PROFILES: Profile[] = ["battery", "ac", "egpu"];

interface PowerState {
  profile: Profile;
  isPluggedIn: boolean;
  hasEgpu: boolean;
}

interface RunningGame {
  appId: string;
  name: string;
  profile: Profile;
  enabled: boolean;
}

interface GameConfig {
  appId: string;
  name: string;
  battery: string[];
  ac: string[];
  egpu: string[];
}

interface AnalysisFile {
  dest: string;
  status: "applied" | "missing" | "error";
  changed: boolean;
  error?: string;
  source_md5?: string | null;
  before_md5?: string | null;
  after_md5?: string | null;
}

interface ApplyAnalysis {
  appId: string;
  profile: Profile;
  source: string;
  verdict_code: string;
  verdict_args: Record<string, string | number>;
  diagnosis_code: string;
  diagnosis_args: Record<string, string | number>;
  total: number;
  failed: number;
  missing: number;
  files: AnalysisFile[];
  ts: number;
}

interface BeforeLaunchResult {
  restoredCount: number;
  profile: Profile;
  appId: string;
}

interface SaveResult {
  success: boolean;
  savedCount?: number;
  totalCount?: number;
  profile?: Profile;
  appId?: string;
  name?: string;
  error?: string;
}

interface ApplyResult {
  success: boolean;
  restoredCount: number;
  profile: Profile;
  appId: string;
  error?: string | null;
}

interface Prefs {
  notify: boolean;
}

// ---------------------------------------------------------------------------
// RPC callables
// ---------------------------------------------------------------------------

const refreshPowerState = callable<[], PowerState>("refresh_power_state");
const onGameLaunch = callable<[appId: string], BeforeLaunchResult>("on_game_launch");
const onGameEnd = callable<[appId: string], void>("on_game_end");
const getRunningGame = callable<[], RunningGame | null>("get_running_game");
const saveCurrentConfig = callable<[], SaveResult>("save_current_config");
const applyCurrentProfile = callable<[], ApplyResult>("apply_current_profile");
const getAllGameConfigs = callable<[], GameConfig[]>("get_all_game_configs");
const setGameEnabled = callable<
  [appId: string, enabled: boolean],
  { appId: string; enabled: boolean }
>("set_game_enabled");
const getPrefs = callable<[], Prefs>("get_prefs");
const setNotifyPref = callable<[enabled: boolean], Prefs>("set_notify");
const deleteProfile = callable<[appId: string, profile: Profile], void>("delete_profile");
const deleteGame = callable<[appId: string], void>("delete_game");
const clearAllPresets = callable<[], { success: boolean; removed?: number }>("clear_all_presets");

// ---------------------------------------------------------------------------
// Localization
// ---------------------------------------------------------------------------

type Lang = "ru" | "en";

const detectLang = (): Lang => {
  const list: string[] = [];
  try {
    if (Array.isArray(navigator.languages)) list.push(...navigator.languages);
    if (navigator.language) list.push(navigator.language);
  } catch {
    // ignore
  }
  for (const code of list) {
    const c = String(code).toLowerCase();
    if (c.startsWith("ru")) return "ru";
    if (c.startsWith("en")) return "en";
  }
  return "en";
};

const lang: Lang = detectLang();

const STRINGS: Record<Lang, Record<string, string>> = {
  ru: {
    tabGame: "Игра",
    tabGames: "Игры",
    tabSettings: "Настройки",

    profileBattery: "Батарея",
    profileAc: "Сеть",
    profileEgpu: "eGPU",

    powerState: "Питание",
    pluggedIn: "От сети",
    egpuConnected: "eGPU подключена",

    runningGame: "Запущенная игра",
    trackToggle: "Отслеживать эту игру",

    saveConfig: "Сохранить настройки",
    applyProfile: "Применить профиль",
    saveFailed: "Не удалось сохранить: {error}",

    noGames: "Нет отслеживаемых игр",
    noGamesHint: "Запустите игру и нажмите «Сохранить настройки» — игра появится в этом списке",
    profileFiles: "{n} файл(ов)",
    deleteProfileConfirm: "Удалить пресет профиля {profile} для игры {name}?",
    deleteGameConfirm: "Удалить все пресеты для игры {name}?",

    notify: "Уведомления",
    notifyHint: "Показывать уведомление при автоматическом применении пресета",
    clearAll: "Удалить все пресеты",
    clearAllConfirm: "Удалить все сохранённые пресеты для всех игр? Действие нельзя отменить.",

    current: "Текущий",
    saving: "Сохранение...",
    applying: "Применение...",
    saveCurrent: "Сохранить текущие настройки ({profile})",
    applyPreset: "Применить пресет ({profile})",
    disableTracking: "Отключить отслеживание",
    trackingEnabled: "Отслеживание включено",
    createPresets: "Создать раздельные пресеты для этой игры",
    configuredGames: "Настроенные игры",
    appId: "ID",
    appIdFull: "App ID",
    filesCount: "{count} файл(ов)",
    noConfigs: "конфиги не сохранены",
    deletePreset: "Удалить пресет {profile}",
    autoApply: "Авто-применение при запуске: по кнопке Play",
    back: "← Назад",
    clearGameBtn: "Очистить сохранённые настройки игры",
    confirmClearGameTitle: "Очистить настройки игры?",
    confirmClearGameDesc:
      "Все сохранённые пресеты для «{name}» будут удалены. Действие нельзя отменить.",
    confirmClearAllTitle: "Очистить все сохранённые настройки?",
    confirmClearAllDesc:
      "Будут удалены все пресеты для всех игр. Действие нельзя отменить.",
    okClear: "Очистить",
    cancel: "Отмена",
    clearedGame: "Настройки игры очищены",
    clearedAll: "Все сохранённые настройки очищены",
    clearFailed: "Не удалось очистить",
    toastApplied: "Применён пресет",
    toastSaved: "Сохранён пресет",
  },
  en: {
    tabGame: "Game",
    tabGames: "Games",
    tabSettings: "Settings",

    profileBattery: "Battery",
    profileAc: "AC",
    profileEgpu: "eGPU",

    powerState: "Power",
    pluggedIn: "On AC",
    egpuConnected: "eGPU connected",

    runningGame: "Running game",
    trackToggle: "Track this game",

    saveConfig: "Save settings",
    applyProfile: "Apply profile",
    saveFailed: "Save failed: {error}",
    appliedNone: "No saved preset for this profile",

    noGames: "No tracked games",
    noGamesHint: "Launch a game and press “Save settings” — the game will appear in this list",
    profileFiles: "{n} file(s)",
    deleteProfileConfirm: "Delete the {profile} preset for {name}?",
    deleteGameConfirm: "Delete all presets for {name}?",

    notify: "Notifications",
    notifyHint: "Show a toast when a preset is applied automatically",
    clearAll: "Delete all presets",
    clearAllConfirm:
      "All saved presets for all games will be deleted. This cannot be undone.",

    current: "Current",
    saving: "Saving...",
    applying: "Applying...",
    saveCurrent: "Save current settings ({profile})",
    applyPreset: "Apply preset ({profile})",
    disableTracking: "Disable tracking",
    trackingEnabled: "Tracking enabled",
    createPresets: "Create separate presets for this game",
    configuredGames: "Configured Games",
    appId: "ID",
    appIdFull: "App ID",
    filesCount: "{count} file(s)",
    noConfigs: "no configs saved",
    deletePreset: "Delete {profile} preset",
    autoApply: "Auto-apply on launch: on Play press",
    back: "← Back",
    clearGameBtn: "Clear saved settings for this game",
    confirmClearGameTitle: "Clear game settings?",
    confirmClearGameDesc:
      "All saved presets for “{name}” will be deleted. This cannot be undone.",
    confirmClearAllTitle: "Clear all saved settings?",
    confirmClearAllDesc:
      "All presets for every game will be deleted. This cannot be undone.",
    okClear: "Clear",
    cancel: "Cancel",
    clearedGame: "Game settings cleared",
    clearedAll: "All saved settings cleared",
    clearFailed: "Failed to clear",
    toastApplied: "Preset applied",
    toastSaved: "Preset saved",
  },
};

const t = (key: string, args?: Record<string, string | number>): string => {
  let text = STRINGS[lang][key] ?? STRINGS.en[key] ?? key;
  if (args) {
    for (const [k, v] of Object.entries(args)) {
      text = text.replace(`{${k}}`, String(v));
    }
  }
  return text;
};

const profileName = (p: Profile): string => t(`profile${p[0].toUpperCase()}${p.slice(1)}`);

// ---------------------------------------------------------------------------
// Formatting helpers
// ---------------------------------------------------------------------------

// The notification flag is owned by the backend (prefs file). This mirror is
// only for the apply_analysis toast listener, which fires outside React; it is
// synced from getPrefs() on mount and by the settings toggle.
const notifyRef = { current: true };

function confirmDialog(opts: {
  title: string;
  description?: string;
  okText: string;
  onOk: () => void;
}) {
  showModal(
    <ConfirmModal
      strTitle={opts.title}
      strDescription={opts.description}
      strOKButtonText={opts.okText}
      strCancelButtonText={t("cancel")}
      onOK={opts.onOk}
    />
  );
}

// ---------------------------------------------------------------------------
// Panel content
// ---------------------------------------------------------------------------

function Content() {
  const [powerState, setPowerState] = useState<PowerState | null>(null);
  const [runningGame, setRunningGame] = useState<RunningGame | null>(null);
  const [games, setGames] = useState<GameConfig[]>([]);
  const [saving, setSaving] = useState(false);
  const [applying, setApplying] = useState(false);
  const [selectedGame, setSelectedGame] = useState<GameConfig | null>(null);
  const [notify, setNotify] = useState(true);
  const [tab, setTab] = useState("game");

  const loadData = async (): Promise<GameConfig[]> => {
    try {
      // Trigger a fresh power-state recomputation and get current state
      const ps = await refreshPowerState();
      setPowerState(ps);

      // Get the currently running game, if any
      const game = await getRunningGame();
      setRunningGame(game);

      // Get all tracked games from the backend
      const list = await getAllGameConfigs();
      setGames(list);
      return list;
    } catch (error) {
      console.error("Failed to load data:", error);
      return [];
    }
  };

  // Load data on mount and subscribe to backend events
  useEffect(() => {
    const onPowerChanged = (ps: PowerState) => setPowerState(ps);
    const onGameChanged = (game: RunningGame | null) => setRunningGame(game);
    const onAnalysisToast = (info: ApplyAnalysis) => {
      if (!notifyRef.current) return;
      toaster.toast({
        title: t("toastApplied"),
        body: String(info?.profile ?? "current").toUpperCase(),
      });
    };
    addEventListener<[PowerState]>("power_state_changed", onPowerChanged);
    addEventListener<[RunningGame | null]>("game_state_changed", onGameChanged);
    addEventListener<[ApplyAnalysis]>("apply_analysis", onAnalysisToast);

    // The backend prefs file is the single source of truth for the
    // notification flag — read it once, never stored locally.
    getPrefs()
      .then((p) => {
        notifyRef.current = p.notify;
        setNotify(p.notify);
      })
      .catch(() => {});
    loadData();
    return () => {
      removeEventListener("apply_analysis", onAnalysisToast);
      removeEventListener("power_state_changed", onPowerChanged);
      removeEventListener("game_state_changed", onGameChanged);
    };
  }, []);

  const handleSaveCurrent = async () => {
    setSaving(true);
    try {
      const result = await saveCurrentConfig();
      if (result?.success) {
        if (notifyRef.current) {
          toaster.toast({
            title: t("toastSaved"),
            body: (result.profile ?? powerState?.profile ?? "current")
              .toString()
              .toUpperCase(),
          });
        }
        await loadData();
      } else {
        toaster.toast({
          title: t("saveFailed"),
          body: result?.error ?? "No config files were saved",
        });
      }
    } catch (error) {
      console.error("save_current_config error:", error);
      const message =
        (error as Error)?.message ?? String(error ?? "Unknown error");
      toaster.toast({ title: t("saveFailed"), body: message });
    } finally {
      setSaving(false);
    }
  };

  const handleApplyProfile = async () => {
    setApplying(true);
    try {
      const result = await applyCurrentProfile();
      // The success toast comes from the apply_analysis event listener (so it
      // respects the notifications toggle and never doubles up).
      if (!result?.success) {
        toaster.toast({
          title: t("applyFailed"),
          body: result?.error ?? t("appliedNone"),
        });
      }
    } catch (error) {
      console.error("apply_current_profile error:", error);
      const message =
        (error as Error)?.message ?? String(error ?? "Unknown error");
      toaster.toast({ title: t("applyFailed"), body: message });
    } finally {
      setApplying(false);
    }
  };

  const handleSetEnabled = async (appId: string, enabled: boolean) => {
    try {
      const result = await setGameEnabled(appId, enabled);
      if (enabled && result?.enabled) {
        toaster.toast({ title: t("trackingEnabled"), body: "" });
      }
      await loadData();
    } catch (error) {
      console.error("set_game_enabled error:", error);
      const message = (error as Error)?.message ?? String(error);
      toaster.toast({ title: t("clearFailed"), body: message });
    }
  };

  const handleToggleNotify = async (checked: boolean) => {
    // Optimistic update; the backend prefs file is the single source of truth.
    notifyRef.current = checked;
    setNotify(checked);
    try {
      const res = await setNotifyPref(checked);
      notifyRef.current = res.notify;
      setNotify(res.notify);
    } catch (error) {
      console.error("set_notify error:", error);
      // Roll the mirror back to the backend value.
      try {
        const p = await getPrefs();
        notifyRef.current = p.notify;
        setNotify(p.notify);
      } catch {
        /* keep the optimistic value */
      }
    }
  };

  const handleClearAll = () => {
    confirmDialog({
      title: t("confirmClearAllTitle"),
      description: t("confirmClearAllDesc"),
      okText: t("okClear"),
      onOk: async () => {
        try {
          const res = await clearAllPresets();
          if (res?.success) {
            toaster.toast({ title: t("clearedAll"), body: "" });
            setSelectedGame(null);
            await loadData();
          } else {
            toaster.toast({ title: t("clearFailed"), body: "" });
          }
        } catch (error) {
          console.error("clear_all_presets error:", error);
          toaster.toast({ title: t("clearFailed"), body: "" });
        }
      },
    });
  };

  const handleClearGame = (game: GameConfig) => {
    confirmDialog({
      title: t("confirmClearGameTitle"),
      description: t("confirmClearGameDesc", { name: game.name }),
      okText: t("okClear"),
      onOk: async () => {
        try {
          await deleteGame(game.appId);
          toaster.toast({ title: t("clearedGame"), body: "" });
          setSelectedGame(null);
          await loadData();
        } catch (error) {
          console.error("delete_game error:", error);
          toaster.toast({ title: t("clearFailed"), body: "" });
        }
      },
    });
  };

  const handleDeleteProfile = (game: GameConfig, profile: Profile) => {
    confirmDialog({
      title: t("deletePreset", { profile: profileName(profile) }),
      description: t("deleteProfileConfirm", {
        profile: profileName(profile),
        name: game.name,
      }),
      okText: t("okClear"),
      onOk: async () => {
        try {
          await deleteProfile(game.appId, profile);
          await loadData();
        } catch (error) {
          console.error("Failed to delete profile:", error);
          toaster.toast({ title: t("clearFailed"), body: "" });
        }
      },
    });
  };

  const gameTab = (
    <>
      <PanelSection title={t("powerState")}>
        {powerState && (
          <PanelSectionRow>
            <div>
              {t("current")}: {powerState.profile.toUpperCase()}
              {powerState.isPluggedIn ? ` · ${t("pluggedIn")}` : ""}
              {powerState.hasEgpu ? ` · ${t("egpuConnected")}` : ""}
            </div>
          </PanelSectionRow>
        )}
      </PanelSection>

      {runningGame && (
        <PanelSection title={t("runningGame")}>
          <PanelSectionRow>
            <div style={{ wordBreak: "break-word" }}>
              {runningGame.name}
              <br />
              {t("appId")}: {runningGame.appId}
            </div>
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField
              label={t("trackToggle")}
              checked={runningGame.enabled}
              onChange={(checked: boolean) =>
                handleSetEnabled(runningGame.appId, checked)
              }
            />
          </PanelSectionRow>
          {runningGame.enabled && (
            <>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={saving}
                  onClick={handleSaveCurrent}
                >
                  {saving
                    ? t("saving")
                    : t("saveCurrent", {
                        profile: (
                          runningGame.profile ?? "current"
                        ).toUpperCase(),
                      })}
                </ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={applying}
                  onClick={handleApplyProfile}
                >
                  {applying
                    ? t("applying")
                    : t("applyPreset", {
                        profile: (
                          powerState?.profile ??
                          runningGame.profile ??
                          "current"
                        ).toUpperCase(),
                      })}
                </ButtonItem>
              </PanelSectionRow>
            </>
          )}
        </PanelSection>
      )}
    </>
  );

  const gamesTab = (
    <>
      {selectedGame ? (
        <PanelSection title={selectedGame.name}>
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={() => setSelectedGame(null)}>
              {t("back")}
            </ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <div>
              {t("appIdFull")}: {selectedGame.appId}
            </div>
          </PanelSectionRow>
          {PROFILES.map((profileType) => {
            const paths = selectedGame[profileType] ?? [];
            const hasPaths = paths.length > 0;
            return (
              <Fragment key={profileType}>
                <PanelSectionRow>
                  <div>
                    {profileName(profileType)}:{" "}
                    {hasPaths
                      ? t("filesCount", { count: paths.length })
                      : t("noConfigs")}
                  </div>
                </PanelSectionRow>
                {hasPaths && (
                  <PanelSectionRow>
                    <ul
                      style={{
                        margin: 0,
                        padding: 0,
                        listStyle: "none",
                        maxHeight: "8em",
                        overflowY: "auto",
                      }}
                    >
                      {paths.map((configPath, idx) => (
                        <li
                          key={idx}
                          title={configPath}
                          style={{
                            fontSize: "0.75em",
                            opacity: 0.7,
                            wordBreak: "break-all",
                            overflowWrap: "anywhere",
                          }}
                        >
                          {configPath.split("/").pop()}
                        </li>
                      ))}
                    </ul>
                  </PanelSectionRow>
                )}
                {hasPaths && (
                  <PanelSectionRow>
                    <ButtonItem
                      layout="below"
                      onClick={() => handleDeleteProfile(selectedGame, profileType)}
                    >
                      {t("deletePreset", {
                        profile: profileName(profileType),
                      })}
                    </ButtonItem>
                  </PanelSectionRow>
                )}
              </Fragment>
            );
          })}
          <PanelSectionRow>
            <div>{t("autoApply")}</div>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              onClick={() => handleSetEnabled(selectedGame.appId, false)}
            >
              {t("disableTracking")}
            </ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={() => handleClearGame(selectedGame)}>
              {t("clearGameBtn")}
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      ) : (
        <PanelSection title={t("configuredGames")}>
          {games.length === 0 ? (
            <PanelSectionRow>
              <div>
                {t("noGames")}
                <br />
                {t("noGamesHint")}
              </div>
            </PanelSectionRow>
          ) : (
            games.map((game) => {
              const saved = PROFILES.filter((p) => (game[p] ?? []).length > 0)
                .map((p) => profileName(p))
                .join(" · ");
              return (
                <PanelSectionRow key={game.appId}>
                  <ButtonItem
                    layout="below"
                    onClick={() => setSelectedGame(game)}
                  >
                    <div style={{ wordBreak: "break-word" }}>{game.name}</div>
                    <div style={{ fontSize: "0.75em", opacity: 0.7 }}>
                      {t("appId")}: {game.appId}
                      {saved ? ` · ${saved}` : ""}
                    </div>
                  </ButtonItem>
                </PanelSectionRow>
              );
            })
          )}
        </PanelSection>
      )}
    </>
  );

  const settingsTab = (
    <PanelSection title={t("tabSettings")}>
      <PanelSectionRow>
        <ToggleField
          label={t("notify")}
          checked={notify}
          onChange={handleToggleNotify}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <div style={{ opacity: 0.8, fontSize: "0.85em" }}>
          {t("notifyHint")}
        </div>
      </PanelSectionRow>
      <PanelSectionRow>
        <ButtonItem layout="below" onClick={handleClearAll}>
          {t("clearAll")}
        </ButtonItem>
      </PanelSectionRow>
    </PanelSection>
  );

  // Steam's Tabs renders its content pane with `position: absolute`, so it
  // needs an ancestor with a *definite* height. On Library/Media pages that
  // ancestor is the full-page layout; inside the Decky Quick-Access popup the
  // wrapper Decky renders auto-sizes to content, so there is no definite
  // height above Tabs and the pane collapses to a sliver (clipped/blank
  // content). Measure the Quick-Access content slot at runtime and set an
  // explicit height on our own wrapper so Tabs has something to anchor to.
  const tabsRef = useRef<HTMLDivElement>(null);
  const [tabsHeight, setTabsHeight] = useState<number | undefined>(undefined);

  useLayoutEffect(() => {
    const root = tabsRef.current;
    if (!root) return;
    const slot = root.closest<HTMLElement>('[id^="quickaccess_content_"]');
    const measure = () => {
      if (!slot) {
        setTabsHeight(Math.round(window.innerHeight * 0.6));
        return;
      }
      const offset =
        root.getBoundingClientRect().top -
        slot.getBoundingClientRect().top +
        slot.scrollTop;
      setTabsHeight(Math.max(0, slot.clientHeight - offset));
    };
    measure();
    const observer = new ResizeObserver(measure);
    if (slot) observer.observe(slot);
    window.addEventListener("resize", measure);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, []);

  return (
    <div ref={tabsRef} style={{ position: "relative", height: tabsHeight }}>
      <Tabs
        activeTab={tab}
        onShowTab={(next: string) => setTab(next)}
        tabs={[
          { id: "game", title: t("tabGame"), content: gameTab },
          { id: "games", title: t("tabGames"), content: gamesTab },
          { id: "settings", title: t("tabSettings"), content: settingsTab },
        ]}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Plugin definition
// ---------------------------------------------------------------------------

export default definePlugin(() => {
  console.log("Decky Settings Changer initializing...");

  // Launch signals only — no Steam API monkeypatching, so the Play button is
  // never delayed. Each signal is forwarded fire-and-forget; the backend
  // session state machine deduplicates (idempotent per session).
  const notifyLaunch = (appId: string) => {
    const id = String(appId);
    if (!id || id === "0") return;
    onGameLaunch(id).catch((e) =>
      console.error("on_game_launch failed:", e)
    );
  };

  let unregisterGameActionTask: (() => void) | null = null;
  let unregisterGameActionStart: (() => void) | null = null;
  let unregisterGameNotifications: (() => void) | null = null;

  // Fires during Steam's launch sequence; "SynchronizingCloud" is before
  // "CreatingProcess" (the exe spawns), so the preset is in place by the time
  // the game boots.
  try {
    const subscription = SteamClient.Apps.RegisterForGameActionTaskChange(
      (_gameActionId, appId, action, requestedAction) => {
        if (action !== "LaunchApp" || !appId || appId === "0") {
          return;
        }
        if (
          requestedAction === "SynchronizingCloud" ||
          requestedAction === "CreatingProcess"
        ) {
          notifyLaunch(appId);
        }
      }
    );
    unregisterGameActionTask = () => subscription.unregister();
  } catch (error) {
    console.error("Failed to register for game action task changes:", error);
  }

  // Fallback signal in case the UI does not route through the task changes.
  try {
    const subscription = SteamClient.Apps.RegisterForGameActionStart(
      (_gameActionId, appId, action) => {
        if (action === "LaunchApp" && appId && appId !== "0") {
          notifyLaunch(appId);
        }
      }
    );
    unregisterGameActionStart = () => subscription.unregister();
  } catch (error) {
    console.error("Failed to register for game action start:", error);
  }

  try {
    const subscription =
      SteamClient.GameSessions.RegisterForAppLifetimeNotifications(
        (notification) => {
          const appId = notification.unAppID;
          // Ignore the Steam client itself and non-game apps (appId 0)
          if (!appId || appId <= 0) {
            return;
          }
          const id = String(appId);
          if (notification.bRunning) {
            notifyLaunch(id);
          } else {
            onGameEnd(id).catch((e) =>
              console.error("on_game_end failed:", e)
            );
          }
        }
      );
    unregisterGameNotifications = () => subscription.unregister();
  } catch (error) {
    console.error(
      "Failed to register for game lifetime notifications:",
      error
    );
  }

  return {
    name: "Settings Changer",
    titleView: (
      <div className={staticClasses.Title}>Decky Settings Changer</div>
    ),
    content: <Content />,
    icon: <BsGpuCard />,
    onDismount() {
      console.log("Unloading");
      unregisterGameNotifications?.();
      unregisterGameActionStart?.();
      unregisterGameActionTask?.();
    },
  };
});
