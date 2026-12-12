import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { IconChevronRight, IconSearch } from "../../ui/icons";

export type PaletteCommand = {
  id: string;
  section: string;
  label: string;
  hint?: string;
  keywords?: string;
  icon?: ReactNode;
  disabled?: boolean;
  searchOnly?: boolean;
  run: () => void;
};

type Props = {
  open: boolean;
  commands: PaletteCommand[];
  onClose: () => void;
};

/** Every query word must appear in label, hint, section or keywords. */
export function filterPaletteCommands(commands: PaletteCommand[], query: string) {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return commands.filter((command) => !command.searchOnly);
  const matches = commands.filter((command) => {
    const haystack =
      `${command.label} ${command.hint ?? ""} ${command.section} ${command.keywords ?? ""}`.toLowerCase();
    return words.every((word) => haystack.includes(word));
  });
  const phrase = words.join(" ");
  const rank = ({ label }: PaletteCommand) => {
    const title = label.toLowerCase();
    return title === phrase ? 0 : title.startsWith(phrase) ? 1 : title.includes(phrase) ? 2 : 3;
  };
  return matches.sort((a, b) => rank(a) - rank(b));
}

export function CommandPalette({ open, commands, onClose }: Props) {
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const results = useMemo(
    () => filterPaletteCommands(commands, query).filter((command) => !command.disabled),
    [commands, query]
  );

  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement;
    setQuery("");
    setCursor(0);
    const frame = window.requestAnimationFrame(() => inputRef.current?.focus());
    return () => {
      window.cancelAnimationFrame(frame);
      if (previous instanceof HTMLElement && previous.isConnected && !document.querySelector("dialog[open]")) {
        previous.focus({ preventScroll: true });
      }
    };
  }, [open]);

  useEffect(() => {
    setCursor(0);
    if (listRef.current) listRef.current.scrollTop = 0;
  }, [query]);

  useEffect(() => {
    listRef.current
      ?.querySelector<HTMLElement>(`[data-index="${cursor}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [cursor]);

  if (!open) return null;

  function runAt(index: number) {
    const command = results[index];
    if (!command) return;
    onClose();
    command.run();
  }

  let lastSection = "";

  return (
    <div className="ui-dialog-scrim shell-palette-scrim" onPointerDown={onClose}>
      <div
        className="shell-palette"
        role="dialog"
        aria-label="Command palette"
        onPointerDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          event.stopPropagation();
          if (event.nativeEvent.isComposing) return;
          if (event.key === "Tab") {
            event.preventDefault();
            inputRef.current?.focus();
          } else if (event.key === "Escape" || ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k")) {
            event.preventDefault();
            onClose();
          } else if (event.key === "ArrowDown") {
            event.preventDefault();
            setCursor((value) => results.length ? (value + 1) % results.length : 0);
          } else if (event.key === "ArrowUp") {
            event.preventDefault();
            setCursor((value) => results.length ? (value + results.length - 1) % results.length : 0);
          } else if (event.key === "Enter") {
            event.preventDefault();
            runAt(cursor);
          }
        }}
      >
        <div className="shell-palette__input">
          <IconSearch size={16} />
          <input
            ref={inputRef}
            value={query}
            placeholder="搜索所有模块、工具和设置…"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-results"
            onChange={(event) => setQuery(event.target.value)}
            aria-label="Search commands"
            aria-activedescendant={results[cursor] ? `palette-${results[cursor].id}` : undefined}
          />
          <kbd className="ui-kbd">Esc</kbd>
        </div>
        <div ref={listRef} id="palette-results" className="shell-palette__list" role="listbox">
          {results.length ? (
            results.map((command, index) => {
              const header = command.section !== lastSection ? command.section : null;
              lastSection = command.section;
              return (
                <div key={command.id}>
                  {header ? <div className="shell-palette__section ui-eyebrow">{header}</div> : null}
                  <button
                    id={`palette-${command.id}`}
                    type="button"
                    tabIndex={-1}
                    role="option"
                    aria-selected={index === cursor}
                    data-index={index}
                    data-active={index === cursor}
                    className="ui-menu__item shell-palette__item"
                    onPointerMove={() => setCursor(index)}
                    onClick={() => runAt(index)}
                  >
                    {command.icon ?? <IconChevronRight />}
                    <span className="ui-menu__item-text">
                      <span>{command.label}</span>
                    </span>
                    {command.hint ? <span className="ui-menu__item-sub">{command.hint}</span> : null}
                  </button>
                </div>
              );
            })
          ) : (
            <div className="shell-palette__empty" role="status">未找到与“{query}”匹配的工具或设置</div>
          )}
        </div>
      </div>
    </div>
  );
}
