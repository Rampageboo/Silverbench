import { createContext } from "react";

export type ToastVariant = string;

export type ToastContextValue = {
  showToast: (message: string, options?: { variant?: ToastVariant; explorerPath?: string }) => void;
};

export const ToastContext = createContext<ToastContextValue | null>(null);
