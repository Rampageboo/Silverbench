import { useEffect } from "react";
import { IconChevronRight } from "../../ui/icons";
import { MODULES, type WorkbenchModuleId } from "../navigation";

export function ModuleChooser({
  backendConnected,
  onReady,
  onSelect
}: {
  backendConnected: boolean;
  onReady?: () => void;
  onSelect: (id: WorkbenchModuleId) => void;
}) {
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
            <span>{backendConnected ? "Backend" : "Offline"}</span>
          </div>
        </header>
        <h1 id="module-chooser-title">选择工作模块</h1>
        <div className="module-chooser__grid">
          {MODULES.map(({ id, label, description, icon: Icon }) => (
            <button
              type="button"
              className="module-card"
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
      </div>
    </section>
  );
}
