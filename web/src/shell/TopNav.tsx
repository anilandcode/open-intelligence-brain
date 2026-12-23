import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { ChevronDown, Moon, Plus, Search, Sun } from "lucide-react";
import type { View } from "../routes";
import { AccountMenu } from "./AccountMenu";
import { BrandMark } from "./BrandMark";
import type { NavItem } from "./navigation";
import type { AuthUser } from "../api";

type TopNavProps = {
  primaryItems: NavItem[];
  moreItems: NavItem[];
  view: View;
  proposalCount: number;
  medium: boolean;
  demo: boolean;
  user?: AuthUser | null;
  status: string;
  engineStatus: string;
  theme: "light" | "dark";
  searchButtonRef: RefObject<HTMLButtonElement | null>;
  onNavigate: (view: View) => void;
  onSearch: () => void;
  onThemeChange: (theme: "light" | "dark") => void;
  onCapture: () => void;
  onChangeAccessToken: () => void;
  onBackup: () => void;
  onSignOut?: () => void;
};

function NavButton({ item, active, proposalCount, onNavigate }: {
  item: NavItem;
  active: boolean;
  proposalCount: number;
  onNavigate: (view: View) => void;
}) {
  const Icon = item.icon;
  const label = item.id === "inbox" && proposalCount > 0 ? `Review ${proposalCount}` : item.future ? `${item.label} Preview` : item.label;
  return (
    <button
      type="button"
      className="ob-popover__item"
      aria-label={label}
      aria-current={active ? "page" : undefined}
      onClick={() => onNavigate(item.id)}
    >
      <Icon size={16} aria-hidden="true"/>
      <span>{item.label}</span>
      {item.id === "inbox" && proposalCount > 0 && <span className="ob-nav-count">{proposalCount}</span>}
      {item.future && <span className="ob-preview-pill">Preview</span>}
    </button>
  );
}

export function TopNav({
  primaryItems,
  moreItems,
  view,
  proposalCount,
  medium,
  demo,
  user,
  status,
  engineStatus,
  theme,
  searchButtonRef,
  onNavigate,
  onSearch,
  onThemeChange,
  onCapture,
  onChangeAccessToken,
  onBackup,
  onSignOut,
}: TopNavProps) {
  const [moreOpen, setMoreOpen] = useState(false);
  const moreWrapRef = useRef<HTMLDivElement>(null);
  const moreButtonRef = useRef<HTMLButtonElement>(null);
  const popoverId = "ob-desktop-more";
  const overflowItems = medium
    ? primaryItems.filter((item) => item.id === "sources" || item.id === "api-keys")
    : [];
  const visiblePrimaryItems = medium
    ? primaryItems.filter((item) => item.id !== "sources" && item.id !== "api-keys")
    : primaryItems;
  const allMoreItems = [...overflowItems, ...moreItems];
  const moreActive = allMoreItems.some((item) => item.id === view);

  const navRef = useRef<HTMLElement>(null);
  const markerRef = useRef<HTMLSpanElement>(null);

  // One marker slides to the open page, so the eye can follow where it went.
  useLayoutEffect(() => {
    const nav = navRef.current;
    const marker = markerRef.current;
    if (!nav || !marker) return;
    const place = () => {
      const current = nav.querySelector<HTMLElement>('.ob-nav-link[aria-current="page"], .ob-more-trigger--active');
      marker.hidden = !current;
      if (!current) return;
      const box = current.getBoundingClientRect();
      marker.style.translate = `${box.left - nav.getBoundingClientRect().left}px 0`;
      marker.style.width = `${box.width}px`;
    };
    place();
    void document.fonts?.ready.then(place);
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [view, moreActive, medium, proposalCount]);

  useEffect(() => {
    if (!moreOpen) return;
    const outside = (event: PointerEvent) => {
      if (!moreWrapRef.current?.contains(event.target as Node)) setMoreOpen(false);
    };
    const keyboard = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setMoreOpen(false);
      moreButtonRef.current?.focus();
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", keyboard);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", keyboard);
    };
  }, [moreOpen]);

  const navigate = (next: View) => {
    setMoreOpen(false);
    onNavigate(next);
  };
  const themeLabel = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";

  return (
    <header className="ob-topnav">
      <div className="ob-topnav__inner">
        <button type="button" className="ob-brand-button" aria-label="Open Brain home" onClick={() => navigate("overview")}>
          <BrandMark/>
          <span className="ob-brand-name">Open Brain</span>
        </button>
        <nav ref={navRef} className="ob-primary-nav" aria-label="Primary navigation">
          {visiblePrimaryItems.map((item) => {
            const label = item.id === "inbox" && proposalCount > 0 ? `Review ${proposalCount}` : item.future ? `${item.label} Preview` : item.label;
            return (
              <button
                type="button"
                className="ob-nav-link"
                key={item.id}
                aria-label={label}
                aria-current={view === item.id ? "page" : undefined}
                onClick={() => navigate(item.id)}
              >
                <span>{item.label}</span>
                {item.id === "inbox" && proposalCount > 0 && <span className="ob-nav-count">{proposalCount}</span>}
                {item.future && <span className="ob-preview-pill">Preview</span>}
              </button>
            );
          })}
          <div className="ob-more-wrap" ref={moreWrapRef}>
            <button
              ref={moreButtonRef}
              type="button"
              className={`ob-more-trigger${moreActive ? " ob-more-trigger--active" : ""}`}
              aria-expanded={moreOpen}
              aria-controls={popoverId}
              onClick={() => setMoreOpen((value) => !value)}
            >
              More <ChevronDown size={14} aria-hidden="true"/>
            </button>
            {moreOpen && (
              <div className="ob-popover" id={popoverId}>
                {allMoreItems.map((item) => (
                  <NavButton
                    key={item.id}
                    item={item}
                    active={view === item.id}
                    proposalCount={proposalCount}
                    onNavigate={navigate}
                  />
                ))}
              </div>
            )}
          </div>
          <span ref={markerRef} className="ob-nav-marker" aria-hidden="true"/>
        </nav>
        <div className="ob-topnav-actions">
          <button
            ref={searchButtonRef}
            type="button"
            className="ob-icon-button"
            aria-label="Search or jump to… ⌘K"
            aria-keyshortcuts="Control+K Meta+K"
            onClick={onSearch}
          >
            <Search size={18} aria-hidden="true"/>
          </button>
          <button
            type="button"
            className="ob-icon-button"
            aria-label={themeLabel}
            onClick={() => onThemeChange(theme === "dark" ? "light" : "dark")}
          >
            {theme === "dark" ? <Sun size={18} aria-hidden="true"/> : <Moon size={18} aria-hidden="true"/>}
          </button>
          <button type="button" className="ob-capture-button" aria-label="Capture source" onClick={onCapture}>
            <Plus size={17} aria-hidden="true"/> Capture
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
      </div>
    </header>
  );
}
