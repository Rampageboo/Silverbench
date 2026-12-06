import { useCallback, useRef, useState } from "react";
import { IconChevronDown } from "../../ui/icons";
import { useDismiss } from "../../ui/useDismiss";
import { MODULES, type WorkbenchModule, type WorkbenchModuleId } from "../navigation";

export function ModuleSwitcher({
  module,
  collapsed,
  onSelect
}: {
  module: WorkbenchModule;
  collapsed: boolean;
  onSelect: (id: WorkbenchModuleId) => void;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(open, [trigger, popover], close);
  const Icon = module.icon;

  return (
    <div className="shell-module">
      <button
        type="button"
        ref={trigger}
        className="shell-module__trigger"
        aria-expanded={open}
        aria-controls={open ? "shell-module-options" : undefined}
        aria-label={`切换模块，当前为 ${module.label}`}
        title={`切换模块 · ${module.label}`}
        onClick={() => setOpen((value) => !value)}
      >
        <Icon size={17} />
        {!collapsed ? (
          <>
            <strong>{module.label}</strong>
            <IconChevronDown size={13} />
          </>
        ) : null}
      </button>
      {open ? (
        <div
          className="ui-menu shell-module__options"
          id="shell-module-options"
          role="group"
          aria-label="切换模块"
          ref={popover}
        >
          {MODULES.map(({ id, label, icon: OptionIcon }) => (
            <button
              type="button"
              key={id}
              className="ui-menu__item"
              aria-pressed={id === module.id}
              onClick={() => {
                close();
                trigger.current?.focus();
                onSelect(id);
              }}
            >
              <OptionIcon size={15} />
              <span>{label}</span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
