import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FeatureErrorBoundary } from "../components/FeatureErrorBoundary";
import { ExplorerMenu } from "../components/ExplorerMenu";
import { KeepAlivePanel, KeepAliveProvider } from "../components/KeepAlivePanel";
import { SETTINGS_PAGES, SettingsModal, type SettingsPage } from "../components/SettingsModal";
import { ImagePoolBadgeProvider } from "../features/image-pool/ImagePoolBadgeProvider";
import { useImagePoolBadge } from "../features/image-pool/useImagePoolBadge";
import { MultimodalControlDock } from "../input/MultimodalControlDock";
import { MultimodalControlProvider } from "../input/MultimodalControlProvider";
import { ALL_TOOLS, type LoraTab } from "../types/tools";
import { IconFolder, IconFolderPlus, IconHistory, IconSettings, IconSidebar } from "../ui/icons";
import { readAppTheme, writeAppTheme } from "./appTheme";
import {
  destinationFor, LAST_TOOL_KEY, MODULES, moduleAllowsTab, TOOL_DESTINATIONS,
  type NavItem, type NavTarget, type WorkbenchModuleId
} from "./navigation";
import { sameWorkspacePath, workspaceDisplayName } from "../workspace/layout";
import { CommandPalette, type PaletteCommand } from "./shell/CommandPalette";
import { MigrationReviewBar } from "./shell/PendingFolderDialog";
import { ModuleChooser } from "./shell/ModuleChooser";
import { Sidebar } from "./shell/Sidebar";
import { WorkspaceLauncherProvider, useWorkspaceLauncher } from "./shell/WorkspaceLauncher";
import { WORKBENCH_TOOL_DEFINITIONS, type WorkbenchToolDefinition } from "./toolRegistry";
import { useWorkspace } from "./useWorkspace";
import "./shell/shell.css";
import "../ui/inspector.css";
import "./app.css";

type WorkbenchBodyProps = { onNativeTabReady?: () => void; backendConnected: boolean };

const SIDEBAR_KEY = "ywb.shell.sidebarCollapsed";

function readSidebarCollapsed() {
  try {
    return window.localStorage.getItem(SIDEBAR_KEY) === "1";
  } catch {
    return false;
  }
}

function toolRequiresWorkspace(tab: string) {
  return Boolean(ALL_TOOLS.find((tool) => tool.tab === tab)?.requiresWorkspace);
}

export function WorkbenchBody(props: WorkbenchBodyProps) {
  const { workspaceRoot, activeTab } = useWorkspace();
  const [moduleId, setModuleId] = useState<WorkbenchModuleId | null>(null);
  const module = MODULES.find((entry) => entry.id === moduleId);
  const requestedTool = !workspaceRoot && module?.workspace && moduleAllowsTab(module, activeTab)
    && toolRequiresWorkspace(activeTab) ? activeTab : null;
  return (
    <MultimodalControlProvider>
      <ImagePoolBadgeProvider workspaceRoot={moduleId === "yolo" ? workspaceRoot : ""}>
        <WorkspaceLauncherProvider
          landingTab={requestedTool ?? (moduleId === "mocap" ? "mocap" : "label")}
          allowWorkspaceDialogs={moduleId === "yolo" || moduleId === "mocap"}
        >
          <WorkbenchShell {...props} moduleId={moduleId} onSelectModule={setModuleId} />
        </WorkspaceLauncherProvider>
      </ImagePoolBadgeProvider>
    </MultimodalControlProvider>
  );
}

function WorkspaceRequired({ onReady }: { onReady?: () => void }) {
  const launcher = useWorkspaceLauncher();
  useEffect(() => {
    onReady?.();
  }, [onReady]);
  return (
    <div className="ui-empty-state shell-requires-ws">
      <span className="ui-empty-state__icon">
        <IconFolder size={20} />
      </span>
      <strong>No workspace open</strong>
      <div className="shell-requires-ws__actions">
        <button type="button" className="ui-btn--solid" onClick={() => void launcher.openFolder()}>
          Open folder…
        </button>
        <button type="button" onClick={launcher.requestCreate}>
          New workspace…
        </button>
      </div>
    </div>
  );
}

function noop() {}

function RegisteredToolPanel({
  definition,
  active,
  workspaceRoot,
  imageWorkspaceTab,
  onReady,
  loraStage
}: {
  definition: WorkbenchToolDefinition;
  active: boolean;
  workspaceRoot: string;
  imageWorkspaceTab: ReturnType<typeof useWorkspace>["imageWorkspaceTab"];
  onReady?: () => void;
  loraStage?: LoraTab;
}) {
  const ToolComponent = definition.component;
  const requiresWorkspace = definition.requiresWorkspace && !workspaceRoot.trim();
  return (
    <KeepAlivePanel
      panelKey={definition.tab}
      persist={definition.keepAlive}
      active={active}
      className={definition.heavy ? "workbench-panel--heavy" : undefined}
    >
      <FeatureErrorBoundary label={definition.label}>
        <Suspense
          fallback={
            <div className="page-loading" role="status">
              Loading {definition.label}…
            </div>
          }
        >
          {requiresWorkspace ? (
            <WorkspaceRequired onReady={onReady} />
          ) : (
            <ToolComponent
              active={active}
              workspaceRoot={workspaceRoot}
              onReady={onReady}
              imageWorkspaceTab={imageWorkspaceTab}
              onImageWorkspaceStatus={noop}
              loraStage={loraStage}
            />
          )}
        </Suspense>
      </FeatureErrorBoundary>
    </KeepAlivePanel>
  );
}

function WorkbenchShell({
  onNativeTabReady,
  backendConnected,
  moduleId,
  onSelectModule
}: WorkbenchBodyProps & {
  moduleId: WorkbenchModuleId | null;
  onSelectModule: (id: WorkbenchModuleId) => void;
}) {
  const { workspaceRoot, activeTab, setActiveTab, imageWorkspaceTab, setImageWorkspaceTab } = useWorkspace();
  const launcher = useWorkspaceLauncher();
  const { imagePoolNewCount } = useImagePoolBadge();
  const [settingsPage, setSettingsPage] = useState<SettingsPage | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [controlsOpen, setControlsOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(readSidebarCollapsed);
  const hasWorkspace = Boolean(workspaceRoot.trim());
  const module = MODULES.find((entry) => entry.id === moduleId);
  const shownTab = module && (moduleAllowsTab(module, activeTab) ? activeTab : module.landing.tab);
  const loraStage = shownTab === "lora" || shownTab === "lora-labels" || shownTab === "lora-train" ? shownTab : undefined;
  const lastTargets = useRef<Partial<Record<WorkbenchModuleId, NavTarget>>>({});

  useEffect(() => {
    if (!moduleId || !shownTab) return;
    const current = destinationFor(moduleId, shownTab, imageWorkspaceTab);
    if (!current || (!hasWorkspace && toolRequiresWorkspace(shownTab))) return;
    try {
      window.localStorage.setItem(LAST_TOOL_KEY, current.id);
    } catch {
      // Navigation still works with local storage disabled.
    }
  }, [moduleId, shownTab, imageWorkspaceTab, hasWorkspace]);

  const toggleCollapsed = useCallback(() => {
    setCollapsed((value) => {
      const next = !value;
      try {
        window.localStorage.setItem(SIDEBAR_KEY, next ? "1" : "0");
      } catch {
        // non-critical
      }
      return next;
    });
  }, []);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.altKey &&
        !event.shiftKey &&
        event.key.toLowerCase() === "k"
      ) {
        if (event.defaultPrevented || event.isComposing || event.repeat ||
            document.querySelector('dialog[open], [aria-modal="true"]:not(.shell-palette)')) return;
        event.preventDefault();
        setPaletteOpen((value) => !value);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const isItemEnabled = useCallback(
    (item: NavItem) => hasWorkspace || !toolRequiresWorkspace(item.target.tab),
    [hasWorkspace]
  );

  const navigate = useCallback(
    async ({ tab, imageTab }: NavTarget) => {
      if (!(await setActiveTab(tab))) return false;
      if (imageTab) setImageWorkspaceTab(imageTab);
      return true;
    },
    [setActiveTab, setImageWorkspaceTab]
  );

  const selectModule = useCallback(
    async (id: WorkbenchModuleId, destination?: NavTarget) => {
      if (module?.id === id) {
        if (destination) await navigate(destination);
        return;
      }
      const next = MODULES.find((entry) => entry.id === id);
      if (!next) return;
      const target = destination ?? lastTargets.current[id] ?? next.landing;
      if (!(await navigate(target))) return;
      if (module && shownTab) {
        lastTargets.current[module.id] = {
          tab: shownTab,
          imageTab: shownTab === "image-pool" ? imageWorkspaceTab : undefined
        };
      }
      setControlsOpen(false);
      onSelectModule(id);
    },
    [imageWorkspaceTab, module, navigate, onSelectModule, shownTab]
  );

  const commands = useMemo<PaletteCommand[]>(() => {
    const list: PaletteCommand[] = [];
    const navCommand = (item: NavItem, section: string, groupLabel?: string | null): PaletteCommand => {
      const Icon = item.icon;
      return {
        id: `go-${item.id}`,
        section,
        label: item.label,
        keywords: `${module?.label} ${item.keywords} ${groupLabel ?? ""}`,
        icon: <Icon />,
        hint: isItemEnabled(item) ? undefined : "需打开工作区",
        run: () => void navigate(item.target)
      };
    };
    for (const group of module?.groups ?? []) {
      for (const item of group.items) list.push(navCommand(item, "Go to", group.label));
    }
    for (const item of module?.secondary ?? []) list.push(navCommand(item, "More tools"));
    for (const entry of MODULES) {
      if (entry.id === moduleId) continue;
      list.push({
        id: `module-${entry.id}`,
        section: "切换模块",
        label: entry.label,
        keywords: `${entry.id} ${entry.description} ${entry.id === "gallery" || entry.id === "models" ? entry.groups[0].items[0].keywords : ""}`,
        icon: <entry.icon />,
        run: () => void selectModule(entry.id)
      });
    }

    for (const { id, module: owner, item } of TOOL_DESTINATIONS) {
      if (owner.id === moduleId || item.target.tab === "gallery" || item.target.tab === "models") continue;
      // Video capture belongs to both modules. Keep its current context when possible.
      if (item.id === "video-capture" && (module?.workspace || owner.id === "mocap")) continue;
      list.push({
        id: `open-${id}`,
        section: owner.label,
        label: item.label,
        hint: isItemEnabled(item) ? owner.label : `${owner.label} · 需打开工作区`,
        keywords: `${owner.id} ${item.keywords}`,
        icon: <item.icon />,
        searchOnly: true,
        run: () => void selectModule(owner.id, item.target)
      });
    }
    for (const { id, label, icon: Icon, keywords } of SETTINGS_PAGES) {
      list.push({
        id: `settings-${id}`, section: "Settings", label, icon: <Icon />, keywords: `设置 ${keywords}`,
        searchOnly: true, run: () => setSettingsPage(id)
      });
    }
    if (module?.workspace) {
      list.push(
        {
          id: "ws-open",
          section: "Workspace",
          label: "Open workspace folder…",
          keywords: "open folder workspace",
          icon: <IconFolder />,
          run: () => void launcher.openFolder()
        },
        {
          id: "ws-new",
          section: "Workspace",
          label: "New workspace…",
          keywords: "create new workspace",
          icon: <IconFolderPlus />,
          run: launcher.requestCreate
        }
      );
      for (const path of launcher.recent) {
        if (sameWorkspacePath(path, workspaceRoot)) continue;
        list.push({
          id: `ws-recent-${path}`,
          section: "Recent workspaces",
          label: workspaceDisplayName(path),
          hint: path,
          keywords: "recent workspace",
          icon: <IconHistory />,
          run: () => void launcher.openRecent(path)
        });
      }
    }
    list.push(
      {
        id: "app-settings",
        section: "App",
        label: "Settings",
        keywords: "settings preferences 设置",
        icon: <IconSettings />,
        run: () => setSettingsPage("general")
      },
      {
        id: "app-theme",
        section: "App",
        label: "Toggle light / dark theme",
        keywords: "theme dark light paper graphite",
        icon: <IconSettings />,
        run: () => writeAppTheme(readAppTheme() === "paper" ? "graphite" : "paper")
      },
      {
        id: "app-sidebar",
        section: "App",
        label: collapsed ? "Expand sidebar" : "Collapse sidebar",
        keywords: "sidebar collapse expand",
        icon: <IconSidebar />,
        run: toggleCollapsed
      }
    );
    return list;
  }, [
    collapsed,
    isItemEnabled,
    launcher,
    module,
    moduleId,
    navigate,
    selectModule,
    toggleCollapsed,
    workspaceRoot
  ]);

  // workbench--shell / workbench-page keep the legacy tool layout rules applying.
  return (
    <div
      className={`shell workbench--shell${!module ? " shell--choose-module" : collapsed ? " shell--collapsed" : ""}`}
    >
      {module ? (
        <Sidebar
          module={module}
          onSwitchModule={(id) => void selectModule(id)}
          collapsed={collapsed}
          onToggleCollapsed={toggleCollapsed}
          activeTab={shownTab ?? module.landing.tab}
          imageTab={imageWorkspaceTab}
          isItemEnabled={isItemEnabled}
          imagePoolNewCount={imagePoolNewCount}
          backendConnected={backendConnected}
          controlsOpen={controlsOpen}
          onNavigate={(item) => void navigate(item.target)}
          onOpenPalette={() => setPaletteOpen(true)}
          onOpenSettings={() => setSettingsPage("general")}
          onToggleControls={() => setControlsOpen((value) => !value)}
        />
      ) : null}
      <main className="shell-main">
        <div className="shell-banners">
          {!backendConnected ? (
            <div className="shell-offline" role="status" aria-live="polite">
              Backend disconnected — retrying… Restart the app if this persists.
            </div>
          ) : null}
          {module?.workspace ? <MigrationReviewBar /> : null}
        </div>
        <div className="shell-page workbench-page">
          {module ? (
            <KeepAliveProvider>
              {WORKBENCH_TOOL_DEFINITIONS.filter(({ tab }) => tab !== "lora-labels" && tab !== "lora-train").map((definition) => (
                <RegisteredToolPanel
                  key={definition.tab}
                  definition={definition}
                  active={definition.tab === "lora" ? Boolean(loraStage) : shownTab === definition.tab}
                  workspaceRoot={workspaceRoot}
                  imageWorkspaceTab={imageWorkspaceTab}
                  onReady={onNativeTabReady}
                  loraStage={definition.tab === "lora" ? loraStage : undefined}
                />
              ))}
            </KeepAliveProvider>
          ) : (
            <ModuleChooser
              backendConnected={backendConnected}
              onReady={onNativeTabReady}
              onSelect={(id, target) => void selectModule(id, target)}
              onOpenPalette={() => setPaletteOpen(true)}
              onOpenSettings={() => setSettingsPage("general")}
            />
          )}
        </div>
      </main>
      <CommandPalette open={paletteOpen} commands={commands} onClose={() => setPaletteOpen(false)} />
      <ExplorerMenu />
      <SettingsModal open={settingsPage !== null} initialPage={settingsPage ?? "general"} onClose={() => setSettingsPage(null)} />
      <MultimodalControlDock open={controlsOpen} onClose={() => setControlsOpen(false)} />
    </div>
  );
}
