import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ConfirmContext, type ConfirmOptions } from "./confirmContext";
import "./components.css";

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<ConfirmOptions | null>(null);
  const titleId = useId();
  const messageId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const confirmButton = useRef<HTMLButtonElement>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const resolveRef = useRef<((value: boolean) => void) | null>(null);

  const finish = useCallback((confirmed: boolean) => {
    const resolve = resolveRef.current;
    if (!resolve) return;
    resolveRef.current = null;
    if (dialog.current?.open) dialog.current.close();
    if (trigger.current?.isConnected) trigger.current.focus({ preventScroll: true });
    trigger.current = null;
    setState(null);
    resolve(confirmed);
  }, []);

  const confirm = useCallback((options: ConfirmOptions) => {
    // Do not replace the resolver or the text for a pending destructive action.
    if (resolveRef.current) return Promise.resolve(false);
    return new Promise<boolean>((resolve) => {
      const active = document.activeElement;
      trigger.current = active instanceof HTMLElement ? active : null;
      resolveRef.current = resolve;
      setState(options);
    });
  }, []);

  useLayoutEffect(() => {
    if (!state || !dialog.current) return;
    try {
      if (!dialog.current.open) dialog.current.showModal();
      cancelButton.current?.focus({ preventScroll: true });
    } catch {
      finish(false);
    }
  }, [finish, state]);

  useEffect(() => () => {
    resolveRef.current?.(false);
    resolveRef.current = null;
  }, []);

  return (
    <ConfirmContext.Provider value={{ confirm }}>
      {children}
      {state ? (
        <dialog
          ref={dialog}
          className="app-confirm-dialog"
          role="alertdialog"
          aria-modal="true"
          aria-labelledby={titleId}
          aria-describedby={messageId}
          onCancel={(event) => { event.preventDefault(); finish(false); }}
          onClick={(event) => {
            if (event.target !== event.currentTarget) return;
            const rect = event.currentTarget.getBoundingClientRect();
            if (event.clientX < rect.left || event.clientX > rect.right ||
                event.clientY < rect.top || event.clientY > rect.bottom) finish(false);
          }}
          onKeyDown={(event) => {
            // The shell also observes global hotkeys; never pass modal keys to
            // the underlying workspace. The native Escape default stays enabled.
            event.stopPropagation();
            if (event.key !== "Tab") return;
            if (event.shiftKey && event.target === cancelButton.current) {
              event.preventDefault();
              confirmButton.current?.focus();
            } else if (!event.shiftKey && event.target === confirmButton.current) {
              event.preventDefault();
              cancelButton.current?.focus();
            }
          }}
        >
          <h2 id={titleId} className="app-confirm-dialog__title">{state.title || "Confirm"}</h2>
          <p id={messageId} className="app-confirm-dialog__message">{state.message}</p>
          <div className="app-confirm-dialog__actions">
            <button
              ref={cancelButton}
              type="button"
              className="app-confirm-dialog__cancel"
              onClick={() => finish(false)}
            >
              {state.cancelLabel || "Cancel"}
            </button>
            <button
              ref={confirmButton}
              type="button"
              className={`app-confirm-dialog__confirm${state.danger ? " app-confirm-dialog__confirm--danger" : ""}`}
              onClick={() => finish(true)}
            >
              {state.confirmLabel || "Confirm"}
            </button>
          </div>
        </dialog>
      ) : null}
    </ConfirmContext.Provider>
  );
}
