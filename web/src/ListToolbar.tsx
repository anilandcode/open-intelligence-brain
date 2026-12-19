import { useState, type ReactNode } from "react";
import { Search, SlidersHorizontal } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import { useMediaQuery } from "./shell/useMediaQuery";
import { Detail } from "./Detail";
import { motionTokens } from "./components/arc/motion-tokens";

export function Selection({ active, children }: { active: boolean; children: ReactNode }) {
  const reduced = useReducedMotion();
  return <>
    {active && !reduced && <motion.span aria-hidden="true" className="ob-selection" layoutId="indicator" transition={{ duration: motionTokens.duration.fast, ease: motionTokens.ease.standard }} />}
    <span className="ob-choice-label">{children}</span>
  </>;
}

type ToolbarProps = {
  label: string;
  placeholder: string;
  query: string;
  onQuery: (value: string) => void;
  choices: string[];
  onReset: () => void;
  children: ReactNode;
};

export function ListToolbar({ label, placeholder, query, onQuery, choices, onReset, children }: ToolbarProps) {
  const compact = useMediaQuery("(max-width: 880px)");
  const [open, setOpen] = useState(false);
  return (
    <div className="ob-tools">
      <label className="search-field">
        <Search size={17} aria-hidden="true" />
        <input type="search" aria-label={label} placeholder={compact ? "Search" : placeholder} value={query} onChange={e => onQuery(e.target.value)} />
      </label>
      {compact || open ? <>
        <button className="secondary-button" aria-haspopup="dialog" onClick={() => setOpen(true)}>
          <SlidersHorizontal size={16} aria-hidden="true" /> Filters{choices.length ? ` (${choices.length})` : ""}
        </button>
        {open && <Detail title="Filter and sort" onClose={() => setOpen(false)} action="Show results">
          <div className="ob-filter-sheet">
            {children}
            <button className="secondary-button" disabled={!choices.length} onClick={onReset}>Reset filters</button>
          </div>
        </Detail>}
      </> : children}
      {choices.length > 0 && <div className="ob-criteria">
        <span>{choices.join(" · ")}</span>
        <button type="button" onClick={onReset}>Reset filters</button>
      </div>}
    </div>
  );
}
