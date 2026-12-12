import { useEffect, useState } from "react";
import { IconChevronRight, IconHistory, IconSearch, IconSettings } from "../../ui/icons";
import { MODULES, readLastTool, type NavTarget, type WorkbenchModuleId } from "../navigation";

export function ModuleChooser({
  backendConnected,
  onReady,
  onOpenPalette,
  onOpenSettings,
  onSelect
}: {
  backendConnected: boolean;
  onReady?: () => void;
  onSelect: (id: WorkbenchModuleId, target?: NavTarget) => void;
  onOpenPalette: () => void;
  onOpenSettings: () => void;
}) {
  const [recent] = useState(readLastTool);
  useEffect(() => {
    onReady?.();
  }, [onReady]);

  return (
    <section className="module-chooser" aria-labelledby="module-chooser-title">
      <div className="module-chooser__inner">
        <header className="module-chooser__header">
          <div className="module-chooser__brand">
            <img src="/assets/app-icon.png" width={30} height={30} alt="" />
            <span>Silverbench</span>
          </div>
          <div className="shell-status" role="status">
            <span className={`ui-dot ${backendConnected ? "ui-dot--ok" : "ui-dot--danger"}`} />
            <span>{backendConnected ? "后端已连接" : "后端离线"}</span>
            <button className="ui-btn--ghost ui-btn--icon" type="button" aria-label="设置" title="设置" onClick={onOpenSettings}>
              <IconSettings size={17} />
            </button>
          </div>
        </header>
        <div className="module-chooser__title">
          <h1 id="module-chooser-title">选择工作模块</h1>
          <button type="button" className="module-chooser__search" onClick={onOpenPalette}>
            <IconSearch size={15} />搜索工具和设置<kbd className="ui-kbd">Ctrl K</kbd>
          </button>
        </div>
        <div className="module-chooser__grid">
          {MODULES.map(({ id, label, description, icon: Icon }) => (
            <button
              type="button"
              className="module-card"
              data-module={id}
              key={id}
              aria-label={label}
              onClick={() => onSelect(id)}
            >
              <span className="module-card__icon">
                <Icon size={22} />
              </span>
              <span className="module-card__text">
                <strong>{label}</strong>
                <span>{description}</span>
              </span>
              <IconChevronRight size={17} className="module-card__arrow" />
            </button>
          ))}
        </div>
        {recent ? (
          <button className="ui-btn--ghost module-chooser__recent" type="button"
            onClick={() => onSelect(recent.module.id, recent.item.target)}>
            <IconHistory size={15} />
            <span>上次使用</span>
            <strong>{recent.module.label}{recent.item.label === recent.module.label ? "" : ` · ${recent.item.label}`}</strong>
            <IconChevronRight size={14} />
          </button>
        ) : null}
      </div>
    </section>
  );
}
