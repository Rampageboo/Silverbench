import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { API_BASE_URL } from "../api";
import { IconCopy, IconFolder } from "../ui/icons";
import { useToast } from "./useToast";
import "./explorerMenu.css";

type Resource = {
  path?: string;
  galleryId?: string;
  control?: string;
  reference?: string;
  rootId?: string;
  modelId?: string;
  modelRootId?: string;
  render?: string[];
};

const selector = [
  "path", "gallery", "gallery-root", "model", "model-root", "render"
].map((key) => `[data-explorer-${key}]`).join(",");

function resourceAt(target: Element): Resource | null {
  const el = target.closest<HTMLElement>(selector);
  if (!el) return null;
  const data = el.dataset;
  const path = data.explorerPath?.trim();
  const resource: Resource = {
    path, galleryId: data.explorerGallery, rootId: data.explorerGalleryRoot,
    modelId: data.explorerModel, modelRootId: data.explorerModelRoot,
    control: data.explorerControl, reference: data.explorerReference,
    render: data.explorerRender?.split("/")
  };
  return Object.values(resource).some(Boolean) ? resource : null;
}

export function useRevealInExplorer() {
  const { showToast } = useToast();
  return useCallback(async (target: string | Resource) => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/explorer/reveal`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(typeof target === "string" ? { path: target } : target)
      });
      if (!response.ok) {
        const result = await response.json().catch(() => null);
        throw new Error(typeof result?.detail === "string" ? result.detail : "无法在文件资源管理器中定位该资源。");
      }
    } catch (error) {
      showToast(error instanceof Error ? error.message : String(error), { variant: "error" });
    }
  }, [showToast]);
}

type Popup = { resource: Resource; x: number; y: number; origin: HTMLElement; host: HTMLElement };

/** One delegated listener covers virtualized tiles and controls inside native dialogs. */
export function ExplorerMenu() {
  const [popup, setPopup] = useState<Popup>();
  const menu = useRef<HTMLDivElement>(null);
  const reveal = useRevealInExplorer();
  const { showToast } = useToast();

  useEffect(() => {
    function open(event: MouseEvent) {
      if (event.defaultPrevented || !(event.target instanceof Element)) return;
      const origin = event.target.closest<HTMLElement>(selector);
      if (!origin || event.target.closest('textarea, input:not([readonly]):not(:disabled):not([type=range]):not([type=checkbox]), [contenteditable="true"]')) return;
      const resource = resourceAt(origin);
      if (!resource) return;
      event.preventDefault();
      const host = origin.closest<HTMLDialogElement>("dialog[open]") ?? document.body;
      const bounds = origin.getBoundingClientRect();
      const keyboard = !event.clientX && !event.clientY;
      setPopup({ resource, origin, host, x: keyboard ? bounds.left : event.clientX, y: keyboard ? bounds.bottom : event.clientY });
    }
    window.addEventListener("contextmenu", open);
    return () => window.removeEventListener("contextmenu", open);
  }, []);

  useLayoutEffect(() => {
    const element = menu.current;
    if (!popup || !element) return;
    const rect = element.getBoundingClientRect();
    element.style.left = `${Math.max(6, Math.min(popup.x, innerWidth - rect.width - 6))}px`;
    element.style.top = `${Math.max(6, Math.min(popup.y, innerHeight - rect.height - 6))}px`;
    element.querySelector("button")?.focus({ preventScroll: true });
    const close = () => setPopup(undefined);
    const outside = (event: Event) => {
      if (event.target instanceof Node && !element.contains(event.target)) close();
    };
    window.addEventListener("pointerdown", outside, true);
    // Image loading can reflow and scroll a virtual grid after a right-click.
    // Close for user input, never for that incidental scroll event.
    window.addEventListener("wheel", outside, true);
    window.addEventListener("resize", close);
    window.addEventListener("blur", close);
    return () => {
      window.removeEventListener("pointerdown", outside, true);
      window.removeEventListener("wheel", outside, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("blur", close);
    };
  }, [popup]);

  if (!popup) return null;
  const { resource, host, origin } = popup;
  function dismiss() {
    setPopup(undefined);
    if (origin.isConnected) origin.focus({ preventScroll: true });
  }
  return createPortal(
    <div role="menu" aria-label="资源操作" ref={menu} className="resource-menu"
      onPointerDown={(event) => event.stopPropagation()}
      onContextMenu={(event) => event.preventDefault()}
      onKeyDown={(event) => {
        event.stopPropagation();
        if (event.key === "Escape" || event.key === "Tab") {
          event.preventDefault();
          dismiss();
        } else if (["ArrowDown", "ArrowUp"].includes(event.key)) {
          event.preventDefault();
          const buttons = Array.from(event.currentTarget.querySelectorAll("button"));
          const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
          buttons[(index + (event.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length].focus();
        }
      }}>
      <button type="button" role="menuitem" onClick={() => { dismiss(); void reveal(resource); }}>
        <IconFolder />Open in File Explorer
      </button>
      {resource.path ? (
        <button type="button" role="menuitem" onClick={() => {
          dismiss();
          void navigator.clipboard.writeText(resource.path!).then(
            () => showToast("已复制资源路径"),
            () => showToast("无法复制路径", { variant: "error" })
          );
        }}><IconCopy />复制路径</button>
      ) : null}
    </div>, host
  );
}
