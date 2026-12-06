import { useEffect, useRef, useState } from "react";
import { UpdateSettingsSection } from "../features/update/AppUpdate";
import { appSettings, writeAppSettings } from "../api";
import {
  normalizeStartupOverlayMode,
  readStartupOverlayMode,
  writeStartupOverlayMode,
  type StartupOverlayMode
} from "../app/startupOverlayMode";
import { APP_THEME_OPTIONS, readAppTheme, writeAppTheme, type AppTheme } from "../app/appTheme";
import { useWorkspace } from "../app/useWorkspace";
import {
  GALLERY_SETTINGS_LABELS,
  GallerySettingsSection,
  type GallerySettingsPage
} from "../features/gallery/GallerySettingsSection";
import {
  IconClose,
  IconDownload,
  IconFlow,
  IconFolder,
  IconSettings,
  IconSliders,
  IconTag
} from "../ui/icons";
import "./settings.css";

type SettingsModalProps = {
  open: boolean;
  onClose: () => void;
};

type StartupOption = {
  value: StartupOverlayMode;
  title: string;
};

const STARTUP_OPTIONS: StartupOption[] = [
  { value: "overview", title: "Standard" },
  { value: "minimal", title: "Compact" }
];

const SETTINGS_PAGES = [
  { id: "general", label: "General", icon: IconSettings },
  { id: "models", label: GALLERY_SETTINGS_LABELS.models, icon: IconTag },
  { id: "tagging", label: GALLERY_SETTINGS_LABELS.tagging, icon: IconSliders },
  { id: "comfyui", label: GALLERY_SETTINGS_LABELS.comfyui, icon: IconFlow },
  { id: "workspace", label: "Workspace", icon: IconFolder },
  { id: "updates", label: "Updates", icon: IconDownload }
] as const;

type SettingsPage = (typeof SETTINGS_PAGES)[number]["id"];

export function SettingsModal({ open, onClose }: SettingsModalProps) {
  const [mode, setMode] = useState<StartupOverlayMode>(readStartupOverlayMode);
  const [theme, setTheme] = useState<AppTheme>(readAppTheme);
  const [page, setPage] = useState<SettingsPage>("general");
  const dialog = useRef<HTMLDialogElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const { workspace } = useWorkspace();
  const galleryPage: GallerySettingsPage | null =
    page === "models" || page === "tagging" || page === "comfyui" ? page : null;

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (open && !element.open) element.showModal();
    if (!open && element.open) element.close();
  }, [open]);

  useEffect(() => {
    if (panel.current) panel.current.scrollTop = 0;
  }, [page]);

  useEffect(() => {
    if (!open) return;
    setMode(readStartupOverlayMode());
    setTheme(readAppTheme());
    let cancelled = false;
    appSettings()
      .then((settings) => {
        if (cancelled) return;
        if (settings.startupOverlayMode) {
          setMode(normalizeStartupOverlayMode(settings.startupOverlayMode));
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [open]);

  function selectMode(next: StartupOverlayMode) {
    setMode(next);
    writeStartupOverlayMode(next);
    void writeAppSettings({ startupOverlayMode: next }).catch(() => {});
  }

  function selectTheme(next: AppTheme) {
    setTheme(next);
    writeAppTheme(next);
  }

  const workspaceRows: Array<[string, string]> = workspace
    ? [
        ["Name", workspace.name],
        ["Folder", workspace.root],
        ["Format", `v${workspace.formatVersion}`],
        ["Annotations", "labels/, classes.json"],
        ["Datasets", "exports/"],
        ["Snapshots", "versions/"],
        ["Local state", ".rwb/"]
      ]
    : [];

  return (
    <dialog
      ref={dialog}
      className="settings-dialog"
      aria-labelledby="app-settings-title"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <header className="settings-dialog__head">
        <h2 id="app-settings-title">Settings</h2>
        <button
          type="button"
          className="ui-btn--ghost ui-btn--icon"
          aria-label="Close settings"
          onClick={onClose}
        >
          <IconClose size={18} />
        </button>
      </header>
      <div className="settings-layout">
        <nav className="settings-nav" aria-label="Settings categories">
          {SETTINGS_PAGES.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              className="settings-nav__item"
              aria-current={id === page ? "page" : undefined}
              onClick={() => setPage(id)}
            >
              <Icon />
              <span>{label}</span>
            </button>
          ))}
        </nav>
        <div className="settings-panel" ref={panel}>
          <div className="settings-panel__content">
            {page === "general" ? (
              <>
                <h3 className="settings-page__title">General</h3>
                <section className="settings-group">
                  <div className="settings-group__head">
                    <h4>Appearance</h4>
                  </div>
                  <div className="settings-choices">
                    {APP_THEME_OPTIONS.map((option) => (
                      <label
                        key={option.value}
                        className={`settings-choice${theme === option.value ? " is-selected" : ""}`}
                      >
                        <input
                          type="radio"
                          name="appTheme"
                          value={option.value}
                          checked={theme === option.value}
                          onChange={() => selectTheme(option.value)}
                        />
                        <span
                          className={`settings-swatch settings-swatch--${option.value}`}
                          aria-hidden="true"
                        >
                          <i />
                          <i />
                          <i />
                        </span>
                        <span className="settings-choice__copy">
                          <strong>{option.title}</strong>
                        </span>
                      </label>
                    ))}
                  </div>
                </section>

                <section className="settings-group">
                  <div className="settings-group__head">
                    <h4>Startup screen</h4>
                  </div>
                  <div className="ui-seg" role="radiogroup" aria-label="Startup screen">
                    {STARTUP_OPTIONS.map((option) => (
                      <button
                        key={option.value}
                        type="button"
                        role="radio"
                        aria-checked={mode === option.value}
                        aria-pressed={mode === option.value}
                        onClick={() => selectMode(option.value)}
                      >
                        {option.title}
                      </button>
                    ))}
                  </div>
                </section>
              </>
            ) : null}
            {page === "updates" ? <UpdateSettingsSection /> : null}
            {open ? <GallerySettingsSection page={galleryPage} /> : null}
            {page === "workspace" ? (
              <section className="settings-page">
                <h3 className="settings-page__title">Workspace</h3>
                {workspace ? (
                  <dl className="settings-kv">
                    {workspaceRows.map(([key, value]) => (
                      <div key={key}>
                        <dt>{key}</dt>
                        <dd>{value}</dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  <p className="settings-muted">No workspace is open.</p>
                )}
              </section>
            ) : null}
          </div>
        </div>
      </div>
    </dialog>
  );
}
