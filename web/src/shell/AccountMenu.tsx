import { useEffect, useRef, useState } from "react";
import { UserRound } from "lucide-react";

type AccountMenuProps = {
  demo: boolean;
  status: string;
  engineStatus: string;
  onChangeAccessToken: () => void;
  onBackup: () => void;
};

export function AccountMenu({ demo, status, engineStatus, onChangeAccessToken, onBackup }: AccountMenuProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const popoverId = "ob-account-popover";

  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const keyboard = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setOpen(false);
      buttonRef.current?.focus();
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", keyboard);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", keyboard);
    };
  }, [open]);

  return (
    <div className="ob-account-wrap" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="ob-avatar-button"
        aria-label="Account and workspace"
        aria-expanded={open}
        aria-controls={popoverId}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="ob-avatar-disc"><UserRound size={18} aria-hidden="true"/></span>
      </button>
      {open && (
        <div className="ob-account-popover" id={popoverId}>
          <div className="ob-account-workspace">
            <strong>Personal Brain</strong>
            <span>{demo ? "Demo" : "Workspace"}</span>
          </div>
          <div className="ob-account-status">
            <strong>{status}</strong>
            <small>Engine status: {engineStatus}</small>
          </div>
          {!demo && (
            <>
              <button type="button" className="ob-account-action" onClick={onChangeAccessToken}>Change access token</button>
              <button type="button" className="ob-account-action" onClick={() => {
                setOpen(false);
                buttonRef.current?.focus();
                onBackup();
              }}>Backup and restore workspace</button>
            </>
          )}
        </div>
      )}
    </div>
  );
}
