import { useEffect, useRef, type RefObject } from "react";
import { ArrowRight, Home, MessageCircle, MoreHorizontal, Network, Plus, Search, Sun, Moon, X } from "lucide-react";
import type { View } from "../routes";
import { AccountMenu } from "./AccountMenu";
import { BrandMark } from "./BrandMark";
import type { NavItem } from "./navigation";
import type { AuthUser } from "../api";

type MobileNavProps = {
  primaryItems: NavItem[];
  moreItems: NavItem[];
  view: View;
  proposalCount: number;
  demo: boolean;
  user?: AuthUser | null;
  status: string;
  engineStatus: string;
  theme: "light" | "dark";
  moreOpen: boolean;
  searchButtonRef: RefObject<HTMLButtonElement | null>;
  onMoreOpenChange: (open: boolean) => void;
  onNavigate: (view: View) => void;
  onSearch: () => void;
  onThemeChange: (theme: "light" | "dark") => void;
  onCapture: () => void;
  onChangeAccessToken: () => void;
  onBackup: () => void;
  onSignOut?: () => void;
};

export function MobileNav({
  primaryItems,
  moreItems,
  view,
  proposalCount,
  demo,
  user,
  status,
  engineStatus,
  theme,
  moreOpen,
  searchButtonRef,
  onMoreOpenChange,
  onNavigate,
  onSearch,
  onThemeChange,
  onCapture,
  onChangeAccessToken,
  onBackup,
  onSignOut,
}: MobileNavProps) {
  const moreButtonRef = useRef<HTMLButtonElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const dialogId = "ob-mobile-workspace-navigation";
  const mobileItems = [
    ...primaryItems.filter((item) => !["overview", "inbox", "graph"].includes(item.id)),
    ...moreItems,
  ];
  const homeItem = primaryItems.find((item) => item.id === "overview");
  const reviewItem = primaryItems.find((item) => item.id === "inbox");
  const graphItem = primaryItems.find((item) => item.id === "graph");
  const currentInMore = mobileItems.some((item) => item.id === view);

  useEffect(() => {
    if (!moreOpen) return;
    const moreButton = moreButtonRef.current;
    const focusable = () =>
      Array.from(
        dialogRef.current?.querySelectorAll<HTMLElement>(
          'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ) ?? [],
      ).filter((element) => !element.closest("[hidden]") && element.getAttribute("aria-hidden") !== "true");
    closeButtonRef.current?.focus();
    const trap = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onMoreOpenChange(false);
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusable();
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last?.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first?.focus();
      }
    };
    document.addEventListener("keydown", trap);
    return () => {
      document.removeEventListener("keydown", trap);
      moreButton?.focus();
    };
  }, [moreOpen, onMoreOpenChange]);

  const navigate = (next: View) => {
    onMoreOpenChange(false);
    onNavigate(next);
  };
  const themeLabel = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";

  return (
    <>
      <header className="ob-mobile-header" inert={moreOpen}>
        <button type="button" className="ob-brand-button" aria-label="Open Brain home" onClick={() => navigate("overview")}>
          <BrandMark/>
          <span className="ob-brand-name">Open Brain</span>
        </button>
        <div className="ob-mobile-header-actions">
          <button
            ref={searchButtonRef}
            type="button"
            className="ob-icon-button"
            aria-label="Open search"
            aria-keyshortcuts="Control+K Meta+K"
            onClick={onSearch}
          >
            <Search size={18} aria-hidden="true"/>
          </button>
          <AccountMenu
            demo={demo}
            user={user}
            status={status}
            engineStatus={engineStatus}
            onChangeAccessToken={onChangeAccessToken}
            onBackup={onBackup}
            onSignOut={onSignOut}
          />
        </div>
      </header>
      <nav className="ob-bottomnav" aria-label="Primary navigation" inert={moreOpen}>
        {homeItem && (
          <button
            type="button"
            className="ob-bottomnav-item"
            aria-current={view === homeItem.id ? "page" : undefined}
            onClick={() => navigate(homeItem.id)}
          >
            <Home size={19} aria-hidden="true"/><span>Home</span>
          </button>
        )}
        {reviewItem && (
          <button
            type="button"
            className="ob-bottomnav-item"
            aria-label={proposalCount > 0 ? `Review ${proposalCount}` : "Review"}
            aria-current={view === reviewItem.id ? "page" : undefined}
            onClick={() => navigate(reviewItem.id)}
          >
            <MessageCircle size={19} aria-hidden="true"/>
            {proposalCount > 0 && <span className="ob-nav-count">{proposalCount}</span>}
            <span>Review</span>
          </button>
        )}
        <button type="button" className="ob-bottomnav-item ob-bottomnav-item--capture" aria-label="Capture source" onClick={onCapture}>
          <span className="ob-bottomnav-capture"><Plus size={23} aria-hidden="true"/></span>
          <span>Capture</span>
        </button>
        {graphItem && (
          <button
            type="button"
            className="ob-bottomnav-item"
            aria-current={view === graphItem.id ? "page" : undefined}
            onClick={() => navigate(graphItem.id)}
          >
            <Network size={19} aria-hidden="true"/><span>Graph</span>
          </button>
        )}
        <button
          ref={moreButtonRef}
          type="button"
          className="ob-bottomnav-item"
          aria-label="More"
          aria-expanded={moreOpen}
          aria-controls={dialogId}
          aria-current={currentInMore ? "page" : undefined}
          onClick={() => onMoreOpenChange(!moreOpen)}
        >
          <MoreHorizontal size={19} aria-hidden="true"/><span>More</span>
        </button>
      </nav>
      {moreOpen && (
        <div
          className="ob-mobile-sheet-backdrop"
          onClick={(event) => {
            if (event.target === event.currentTarget) onMoreOpenChange(false);
          }}
        >
          <div
            ref={dialogRef}
            className="ob-mobile-sheet"
            id={dialogId}
            role="dialog"
            aria-modal="true"
            aria-label="Workspace navigation"
          >
            <div className="ob-mobile-sheet-heading">
              <h2>Workspace navigation</h2>
              <button ref={closeButtonRef} type="button" className="ob-mobile-sheet-close" aria-label="Close navigation" onClick={() => onMoreOpenChange(false)}>
                <X size={20} aria-hidden="true"/>
              </button>
            </div>
            <div className="ob-mobile-sheet-list">
              {mobileItems.map((item) => {
                const Icon = item.icon;
                const label = item.future ? `${item.label} Preview` : item.label;
                return (
                  <button
                    key={item.id}
                    type="button"
                    className="ob-popover__item"
                    aria-label={label}
                    aria-current={view === item.id ? "page" : undefined}
                    onClick={() => navigate(item.id)}
                  >
                    <Icon size={18} aria-hidden="true"/>
                    <span>{item.label}</span>
                    {item.future && <span className="ob-preview-pill">Preview</span>}
                  </button>
                );
              })}
            </div>
            <button
              type="button"
              className="ob-mobile-sheet-theme"
              aria-label={themeLabel}
              onClick={() => onThemeChange(theme === "dark" ? "light" : "dark")}
            >
              {theme === "dark" ? <Sun size={18} aria-hidden="true"/> : <Moon size={18} aria-hidden="true"/>}
              {themeLabel}
              <ArrowRight size={16} aria-hidden="true"/>
            </button>
          </div>
        </div>
      )}
    </>
  );
}
