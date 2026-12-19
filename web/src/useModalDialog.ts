import { useEffect, useRef } from "react";

export function useModalDialog() {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const previous = document.activeElement;
    const dialog = ref.current;
    if (!dialog) return;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    return () => {
      if (dialog.open && typeof dialog.close === "function") dialog.close();
      if (previous instanceof HTMLElement && previous.isConnected && previous !== document.body &&
          !previous.closest("[inert], [hidden], [aria-hidden=true]")) {
        previous.focus({ preventScroll: true });
      }
      if (document.activeElement === document.body) {
        document.getElementById("main-content")?.focus({ preventScroll: true });
      }
    };
  }, []);
  return ref;
}
