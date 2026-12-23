import { useEffect, useRef, useState } from "react";
import { UserRound } from "lucide-react";
import type { AuthUser } from "../api";

type AccountMenuProps = {
  demo: boolean;
  user?: AuthUser | null;
  status: string;
  engineStatus: string;
  onChangeAccessToken: () => void;
  onBackup: () => void;
  onSignOut?: () => void;
};

function initials(user: AuthUser): string {
  const name = user.display_name.trim();
  if (name) {
    return name
      .split(/\s+/)
      .slice(0, 2)
      .map((part) => part[0])
      .join("")
      .toUpperCase();
  }
  return user.email.trim().slice(0, 1).toUpperCase();
}

export function AccountMenu({
  demo,
  user,
  status,
  engineStatus,
  onChangeAccessToken,
  onBackup,
  onSignOut,
}: AccountMenuProps) {
  const [open, setOpen] = useState(false);
  const [failedPictureUrl, setFailedPictureUrl] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const popoverId = "ob-account-popover";
  const userInitials = user ? initials(user) : "";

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
        aria-label={user ? `Account: ${user.display_name || user.email}` : "Account and workspace"}
        aria-expanded={open}
        aria-controls={popoverId}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="ob-avatar-disc">
          {user?.picture_url && failedPictureUrl !== user.picture_url ? (
            <img
              src={user.picture_url}
              alt=""
              referrerPolicy="no-referrer"
              onError={() => setFailedPictureUrl(user.picture_url ?? "")}
            />
          ) : userInitials ? (
            <span className="ob-avatar-initials" aria-hidden="true">{userInitials}</span>
          ) : (
            <UserRound size={18} aria-hidden="true"/>
          )}
        </span>
      </button>
      {open && (
        <div className="ob-account-popover" id={popoverId}>
          {user && (
            <div className="ob-account-identity">
              <strong>{user.display_name || user.email}</strong>
              {user.email && <span>{user.email}</span>}
            </div>
          )}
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
          {user && onSignOut && (
            <button
              type="button"
              className="ob-account-action"
              onClick={() => {
                setOpen(false);
                onSignOut();
              }}
            >
              Sign out
            </button>
          )}
        </div>
      )}
    </div>
  );
}
