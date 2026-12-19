import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import { motionTokens } from "./components/arc/motion-tokens";
import { useModalDialog } from "./useModalDialog";

export function Detail({ title, onClose, children, action }: { title: string; onClose: () => void; children: ReactNode; action?: string }) {
  const ref = useModalDialog();
  const closing = useRef<Animation | null>(null);

  function dismiss() {
    const dialog = ref.current;
    if (closing.current) return;
    if (!dialog?.animate || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      onClose();
      return;
    }
    const exit = dialog.animate([{ opacity: 1, translate: "0 0" }, { opacity: 0, translate: "var(--ob-drawer-offset)" }], {
      duration: motionTokens.duration.fast * 1000, easing: "ease-in", fill: "forwards",
    });
    closing.current = exit;
    exit.onfinish = () => {
      if (dialog.isConnected && dialog.open) onClose();
    };
  }
  useEffect(() => () => {
    closing.current?.cancel();
    closing.current = null;
  }, []);
  return (
    <dialog ref={ref} className="detail-drawer" aria-label={title} onCancel={e => { e.preventDefault(); dismiss(); }}>
      <header>
        <div><h2>{title}</h2></div>
        <button type="button" className="ghost-icon" aria-label="Close details" onClick={dismiss}><X size={20}/></button>
      </header>
      <div className="detail-body">
        {children}
        {action && <button className="primary-button ob-detail-action" type="button" onClick={dismiss}>{action}</button>}
      </div>
    </dialog>
  );
}
