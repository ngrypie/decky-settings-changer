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
  launch_text: boolean;
}

interface LaunchScreenInfo {
  appId: string;
  profile: Profile;
  enabled: boolean;
  launch_text: boolean;
  ts: number;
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
const setLaunchTextPref = callable<
  [enabled: boolean],
  { launch_text: boolean }
>("set_launch_text");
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
    applyFailed: "Не удалось применить пресет",

    noGames: "Нет отслеживаемых игр",
    noGamesHint: "Запустите игру и нажмите «Сохранить настройки» — игра появится в этом списке",
    profileFiles: "{n} файл(ов)",
    deleteProfileConfirm: "Удалить пресет профиля {profile} для игры {name}?",
    deleteGameConfirm: "Удалить все пресеты для игры {name}?",

    launchText: "Индикация на экране запуска",
    launchTextHint:
      "Внедряется в DOM-дерево экрана запуска игры, чтобы отобразить текущий шаблон настроек графики (для отслеживаемых игр)",
    launchPresetText:
      "В этой игре будет использоваться шаблон настроек графики: {profile}",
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
    applyFailed: "Failed to apply preset",
    appliedNone: "No saved preset for this profile",

    noGames: "No tracked games",
    noGamesHint: "Launch a game and press “Save settings” — the game will appear in this list",
    profileFiles: "{n} file(s)",
    deleteProfileConfirm: "Delete the {profile} preset for {name}?",
    deleteGameConfirm: "Delete all presets for {name}?",

    launchText: "Launch screen indicator",
    launchTextHint:
      "Injected into the DOM of the game launch screen to display the current graphics settings template (tracked games only)",
    launchPresetText:
      "This game will use the graphics settings template: {profile}",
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

// ---------------------------------------------------------------------------
// Launch-screen preset label (module-level: must work with the panel closed)
// ---------------------------------------------------------------------------
// When a tracked game launches, Steam shows a full-screen layout-override
// notification on the app page ("В этой игре будет использоваться изменённый
// рекомендованный шаблон раскладки: <имя>"). With the toggle on we add one
// centered line above its prompt text:
//   "В этой игре будет использоваться шаблон настроек графики: <профиль>"
//
// Our bundle runs in Decky's hidden JS context, so the VISIBLE Big Picture
// document is reached through the loader's window store (the same channel
// the ProtonDB plugin uses):
//   DFL.Router.WindowStore.GamepadUIMainWindowInstance.BrowserWindow.document
// Pure DOM append to Steam's own panel — nothing on the launch path is ever
// awaited or blocked.
//
//   info     — authoritative launch info emitted by the backend session
//              (carries the current toggle state — backend prefs are the
//              single source of truth)
//   node     — the element we injected (null = not present)
const launchScreenState = {
  info: null as LaunchScreenInfo | null,
  node: null as HTMLElement | null,
};

// The visible Big Picture document. Resolved on every call so it keeps
// working across window recreations.
function getBpDocument(): Document | null {
  try {
    const dfl = (
      globalThis as {
        DFL?: {
          Router?: {
            WindowStore?: {
              GamepadUIMainWindowInstance?: {
                BrowserWindow?: { document?: Document };
                m_BrowserWindow?: { document?: Document };
              };
            };
          };
        };
      }
    ).DFL;
    const inst = dfl?.Router?.WindowStore?.GamepadUIMainWindowInstance;
    const bw = inst?.BrowserWindow ?? inst?.m_BrowserWindow;
    return bw?.document ?? null;
  } catch {
    return null;
  }
}

// The layout-override notification panel on the app page.
//   primary  — the hashed root class (stable within a Steam build)
//   fallback — the prompt text (RU/EN), walking up to the container that
//              also holds the gamepad artwork; cheap XPath, gated on the
//              app page route
function findLayoutPanel(doc: Document): Element | null {
  const byClass = doc.querySelector("div.TMbLxXO0hoY-");
  if (byClass) return byClass;
  if (!doc.location.href.includes("/routes/library/app/")) return null;
  const xpath =
    "//div[contains(text(),'шаблон раскладки')] | " +
    "//span[contains(text(),'шаблон раскладки')] | " +
    "//div[contains(text(),'recommended layout')] | " +
    "//span[contains(text(),'recommended layout')]";
  const hit = doc.evaluate(
    xpath,
    doc,
    null,
    XPathResult.FIRST_ORDERED_NODE_TYPE,
    null
  ).singleNodeValue as Element | null;
  let node: Element | null = hit;
  while (node && node !== doc.body) {
    if (node.querySelector("svg")) return node;
    node = node.parentElement;
  }
  return null;
}

// Fills the launch-screen label, rendering the profile name in bold: the
// {profile} placeholder in the template is replaced by a <b> element, all
// other parts stay plain text nodes.
function fillLaunchTextNode(
  node: HTMLElement,
  doc: Document,
  template: string,
  profile: string,
): void {
  node.textContent = "";
  template.split("{profile}").forEach((part, i) => {
    if (i > 0) {
      const bold = doc.createElement("b");
      bold.textContent = profile;
      node.appendChild(bold);
    }
    if (part) node.appendChild(doc.createTextNode(part));
  });
}

function updateLaunchScreen(): void {
  try {
    const st = launchScreenState;
    const info = st.info;
    const show = info !== null && info.enabled && info.launch_text;
    if (!show) {
      if (st.node) {
        st.node.remove();
        st.node = null;
      }
      return;
    }
    const doc = getBpDocument();
    const panel = doc ? findLayoutPanel(doc) : null;
    if (!doc || !panel) {
      if (st.node) {
        st.node.remove();
        st.node = null;
      }
      return;
    }
    const profile = profileName(info.profile);
    const text = t("launchPresetText", { profile });
    // The "launching..." status text; the label is inserted right above it,
    // i.e. between it and the animated container that sits above.
    const prompt =
      panel.querySelector(".tev2Q-4jZFs-") ??
      panel.querySelector(".M7Y4lgo6gPE-");
    const parent = prompt?.parentElement ?? panel;
    let node = st.node;
    if (node && node.isConnected && node.parentElement === parent) {
      if (node.textContent !== text) {
        fillLaunchTextNode(node, doc, t("launchPresetText"), profile);
      }
      return;
    }
    node?.remove();
    node = doc.createElement("div");
    node.className = "dsc-launch-preset-text";
    fillLaunchTextNode(node, doc, t("launchPresetText"), profile);
    const style = node.style;
    // In-flow element: no coordinates to track, the same layout pass that
    // animates the container above pushes this label exactly like the
    // status text below it. Centered with text-align, not flex: in a flex
    // container the text node and the <b> profile name become separate
    // flex items and the space between them is stripped.
    style.width = "100%";
    style.boxSizing = "border-box";
    style.padding = "0 24px";
    style.margin = "16px 0";
    style.textAlign = "center";
    style.overflowWrap = "anywhere";
    style.opacity = "0";
    style.transition = "opacity 400ms ease";
    const view = doc.defaultView;
    if (prompt && view) {
      // Font copied from Steam's own prompt text so it scales with the UI.
      const cs = view.getComputedStyle(prompt);
      style.fontSize = cs.fontSize;
      style.fontFamily = cs.fontFamily;
      style.color = cs.color;
      style.lineHeight = cs.lineHeight;
    }
    parent.insertBefore(node, prompt ?? null);
    st.node = node;
    // Fade in: two rAFs so the node paints once at opacity 0 first, which
    // makes the transition actually run.
    view?.requestAnimationFrame(() =>
      view.requestAnimationFrame(() => {
        node.style.opacity = "1";
      })
    );
  } catch (error) {
    console.error("launch screen label update failed:", error);
  }
}

// Module-scope watcher: the launch screen appears while the Decky panel is
// closed (often before it is ever opened), so the poll must not depend on
// Content being mounted. Started once per bundle load, cleared in
// onDismount.
let launchScreenWatcher: number | null = null;
// Set by Content() so the module-scope tick can keep the slot pinned while
// our wrapper is attached. The Quick-Access popup detaches/reattaches the
// plugin container without remounting, so a one-shot useLayoutEffect is not
// reliable; re-asserting from the tick is cheap (a contains check).
let dscTabsWrap: HTMLElement | null = null;

function ensureTabsSlotFix(): void {
  try {
    const wrap = dscTabsWrap;
    if (!wrap || !wrap.isConnected) return;
    const doc = wrap.ownerDocument;
    const rules =
      ".dsc-tabs-wrap{overflow:hidden}" +
      ".dsc-tabs-wrap>div{height:100%!important;min-height:0!important;max-height:100%!important;top:0!important}" +
      ".dsc-slot-noscroll{overflow:hidden!important}";
    const styleEl = doc.getElementById("dsc-tabs-style");
    if (!styleEl || styleEl.textContent !== rules) {
      const el = styleEl ?? doc.createElement("style");
      el.id = "dsc-tabs-style";
      el.textContent = rules;
      if (!styleEl) doc.head.appendChild(el);
    }
    wrap
      .closest<HTMLElement>('[id^="quickaccess_content_"]')
      ?.classList.add("dsc-slot-noscroll");
  } catch {
    /* ignore */
  }
}

function dscTick(): void {
  updateLaunchScreen();
  ensureTabsSlotFix();
}
dscTick();
launchScreenWatcher = window.setInterval(dscTick, 400);

// Module-scope listener on purpose: the launch screen is shown while the
// Decky panel is closed, so this must not depend on Content being mounted.
const onLaunchInfoEvent = (info: LaunchScreenInfo | null) => {
  if (info) {
    launchScreenState.info = info;
  }
};
addEventListener("launch_screen_info", onLaunchInfoEvent);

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
  const [launchText, setLaunchText] = useState(false);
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
    addEventListener<[PowerState]>("power_state_changed", onPowerChanged);
    addEventListener<[RunningGame | null]>("game_state_changed", onGameChanged);

    // The backend prefs file is the single source of truth for the
    // launch-screen toggle — read it once, never stored locally.
    getPrefs()
      .then((p) => setLaunchText(p.launch_text))
      .catch(() => {});
    loadData();
    return () => {
      removeEventListener("power_state_changed", onPowerChanged);
      removeEventListener("game_state_changed", onGameChanged);
    };
  }, []);

  const handleSaveCurrent = async () => {
    setSaving(true);
    try {
      const result = await saveCurrentConfig();
      if (result?.success) {
        toaster.toast({
          title: t("toastSaved"),
          body: (result.profile ?? powerState?.profile ?? "current")
            .toString()
            .toUpperCase(),
        });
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
      // No success toast by design: only save/track actions notify.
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

  const handleToggleLaunchText = async (checked: boolean) => {
    // Optimistic update; the backend prefs file is the single source of
    // truth. The launch-screen label itself is gated on the toggle value
    // carried by launch_screen_info (emitted per launch), so no local mirror
    // is needed.
    setLaunchText(checked);
    try {
      const res = await setLaunchTextPref(checked);
      setLaunchText(res.launch_text);
    } catch (error) {
      console.error("set_launch_text error:", error);
      // Roll back to the backend value.
      try {
        const p = await getPrefs();
        setLaunchText(p.launch_text);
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
          label={t("launchText")}
          checked={launchText}
          onChange={handleToggleLaunchText}
        />
      </PanelSectionRow>
      <PanelSectionRow>
        <div style={{ opacity: 0.8, fontSize: "0.85em" }}>
          {t("launchTextHint")}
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
    dscTabsWrap = root;
    // Steam's TabRowTabs root sizes itself against the VIEWPORT
    // (height: calc(100vh - header) / 100vh). Inside the Decky Quick-Access
    // popup that is taller than the quickaccess_content slot, so the root
    // overflows our wrapper and the OUTER slot becomes scrollable — pressing
    // Down then slides the whole panel (tab bar included) up under the popup
    // toolbar. Pin the root to our wrapper instead; the absolutely-positioned
    // content pane (inset: 0) then scrolls inside it and the tab bar stays
    // fixed, exactly like on full Steam pages.
    const doc = root.ownerDocument;
    if (doc) {
      // Always (re)write the text: the style element survives plugin
      // reloads in the popup document, so a "create if missing" guard would
      // silently keep stale rules from an older build.
      let styleEl = doc.getElementById("dsc-tabs-style");
      if (!styleEl) {
        styleEl = doc.createElement("style");
        styleEl.id = "dsc-tabs-style";
        doc.head.appendChild(styleEl);
      }
      styleEl.textContent =
        ".dsc-tabs-wrap{overflow:hidden}" +
        ".dsc-tabs-wrap>div{height:100%!important;min-height:0!important;max-height:100%!important;top:0!important}" +
        ".dsc-slot-noscroll{overflow:hidden!important}";
    }
    const slot = root.closest<HTMLElement>('[id^="quickaccess_content_"]');
    // Steam's focus manager scroll-intos-view the newly focused element in
    // every scrollable ancestor. The slot (overflow-y: auto) still has a
    // pixel or two of overflow from the height fit, which lets a focus move
    // onto the tab row nudge the whole panel up under the popup header.
    // Kill slot scrolling while our tab is mounted; the TabContentsScroll
    // pane inside keeps doing the actual scrolling.
    slot?.classList.add("dsc-slot-noscroll");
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
      slot?.classList.remove("dsc-slot-noscroll");
    };
  }, []);

  return (
    <div
      ref={tabsRef}
      className="dsc-tabs-wrap"
      style={{ position: "relative", height: tabsHeight }}
    >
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
      if (launchScreenWatcher !== null) {
        clearInterval(launchScreenWatcher);
        launchScreenWatcher = null;
      }
      removeEventListener("launch_screen_info", onLaunchInfoEvent);
      try {
        launchScreenState.node?.remove();
      } catch {
        /* ignore */
      }
      launchScreenState.node = null;
      unregisterGameNotifications?.();
      unregisterGameActionStart?.();
      unregisterGameActionTask?.();
    },
  };
});
