import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Check, CheckCircle2, Pencil, RotateCcw, SkipForward, Trash2 } from "lucide-react";
import type { Checkup, CheckupItem, CheckupProblem, Knowledge } from "./api";
import { useBrainClient } from "./client";
import { shortDate } from "./dates";
import { EmptyState, LoadingState } from "./LivePages";
import { plainText } from "./text";

const PROBLEMS: Record<CheckupProblem, string> = {
  cut_off: "Looks cut off",
  formatting: "Has leftover formatting marks",
  short: "Very short",
};
const NEXT_REVIEW_DAYS = 90;
const message = (error: unknown) => (error instanceof Error ? error.message : "That did not save. Try again.");

/** Approved facts nobody has confirmed one by one: read each beside its source, then keep, fix or retire it. */
export function CheckupView({ onChanged, onNotice, onError }: { onChanged: () => Promise<void>; onNotice: (value: string) => void; onError: (value: string) => void }) {
  const client = useBrainClient();
  const [queue, setQueue] = useState<CheckupItem[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [checked, setChecked] = useState(0);
  const [remaining, setRemaining] = useState(0);
  const [retired, setRetired] = useState<Knowledge[]>([]);
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false);
  const changed = useRef(false);

  const show = useCallback(([report, taken]: [Checkup, Knowledge[]]) => {
    setQueue(report.items);
    setRemaining(report.remaining);
    setChecked(report.kept + report.retired);
    setRetired(taken);
  }, []);
  const load = async () => show(await Promise.all([client.checkup(), client.retiredKnowledge()]));

  useEffect(() => {
    let live = true;
    Promise.all([client.checkup(), client.retiredKnowledge()])
      .then((result) => { if (live) show(result); })
      .catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [client, show]);

  // The other pages reload once, when the reviewer leaves, not after every decision.
  const refresh = useRef(onChanged);
  useEffect(() => { refresh.current = onChanged; }, [onChanged]);
  useEffect(() => () => { if (changed.current) void refresh.current(); }, []);

  const current = queue?.[0];
  const currentId = current?.knowledge.id;
  useEffect(() => {
    if (!moved.current) return;
    moved.current = false;
    heading.current?.focus();
  }, [currentId]);

  async function decide(action: (item: Knowledge) => Promise<Knowledge>, notice: string) {
    if (!current || saving) return;
    setSaving(true);
    try {
      const result = await action(current.knowledge);
      changed.current = true;
      moved.current = true;
      setDraft(null);
      setRemaining((count) => Math.max(0, count - 1));
      setChecked((count) => count + 1);
      if (result.status === "retired") setRetired((items) => [result, ...items]);
      const rest = (queue ?? []).slice(1);
      setQueue(rest);
      onNotice(notice);
      if (rest.length === 0) await load();
    } catch (error) { onError(message(error)); }
    finally { setSaving(false); }
  }

  const keep = () => decide((item) => client.markReviewed(item.id, NEXT_REVIEW_DAYS), `Kept. It comes back in ${NEXT_REVIEW_DAYS} days.`);
  const retire = () => decide((item) => client.retireKnowledge(item.id, "Retired during the fact check"), "Retired. You can restore it below.");
  const fix = () => { if (current) setDraft(current.suggestion ?? current.knowledge.statement); };
  function skip() {
    if (!queue || queue.length < 2) return;
    moved.current = true;
    setDraft(null);
    setQueue([...queue.slice(1), queue[0]]);
  }
  function saveFix(event: FormEvent) {
    event.preventDefault();
    const wording = draft?.trim() ?? "";
    void decide((item) => client.supersedeKnowledge(item.id, wording, item.rationale, "Corrected during the fact check"), "Fixed. The earlier wording stays in its history.");
  }

  async function restore(item: Knowledge) {
    setSaving(true);
    try {
      await client.restoreKnowledge(item.id);
      changed.current = true;
      onNotice("Restored to approved knowledge.");
      await load();
    } catch (error) { onError(message(error)); }
    finally { setSaving(false); }
  }

  const shortcuts = useRef<(event: KeyboardEvent) => void>(() => {});
  useEffect(() => {
    shortcuts.current = (event) => {
      if (event.metaKey || event.ctrlKey || event.altKey || event.repeat || saving || !current) return;
      if (event.key === "Escape" && draft !== null) { setDraft(null); moved.current = false; heading.current?.focus(); return; }
      const target = event.target as HTMLElement | null;
      if (draft !== null || target?.closest?.("input, textarea, select, [contenteditable], dialog, [role='dialog'], [role='menu']")) return;
      const action = { k: keep, f: fix, r: retire, s: skip }[event.key.toLowerCase()];
      if (!action) return;
      event.preventDefault();
      void action();
    };
  });
  useEffect(() => {
    const listen = (event: KeyboardEvent) => shortcuts.current(event);
    document.addEventListener("keydown", listen);
    return () => document.removeEventListener("keydown", listen);
  }, []);

  if (failed) return <EmptyState icon={<RotateCcw />} title="Could not load the facts">Check your connection, then open this page again.</EmptyState>;
  if (!queue) return <LoadingState />;
  const total = checked + remaining;
  const base = window.location.hash.startsWith("#/demo/") ? "demo" : "console";
  const wording = draft?.trim() ?? "";

  return (
    <section className="ob-checkup" aria-label="Fact check">
      <div className="ob-checkup-progress">
        <p role="status"><strong>{checked}</strong> of {total} checked{remaining > 0 ? `, ${remaining} to go` : ""}</p>
        <progress aria-label="Facts checked" value={checked} max={Math.max(total, 1)} />
      </div>

      {current ? (
        <article className="ob-checkup-card" key={current.knowledge.id}>
          <div className="ob-checkup-fact">
            <p className="ob-checkup-meta">
              <span className="type-chip">{current.knowledge.type}</span>
              <span>Approved {shortDate(current.knowledge.approved_at)}</span>
              {current.problems.map((problem) => <span className="warning-chip" key={problem}>{PROBLEMS[problem] ?? problem}</span>)}
            </p>
            <h2 ref={heading} tabIndex={-1}>{current.knowledge.statement}</h2>
            {draft === null ? (
              <>
                {current.suggestion && <div className="ob-checkup-suggestion"><h3>The full sentence in the source</h3><p>{current.suggestion}</p></div>}
                <div className="ob-checkup-actions">
                  <button className="primary-button" type="button" aria-keyshortcuts="k" disabled={saving} onClick={() => void keep()}><Check size={16} aria-hidden="true" /> Keep <kbd aria-hidden="true">K</kbd></button>
                  <button className="secondary-button" type="button" aria-keyshortcuts="f" disabled={saving} onClick={fix}><Pencil size={16} aria-hidden="true" /> Fix <kbd aria-hidden="true">F</kbd></button>
                  <button className="secondary-button" type="button" aria-keyshortcuts="r" disabled={saving} onClick={() => void retire()}><Trash2 size={16} aria-hidden="true" /> Retire <kbd aria-hidden="true">R</kbd></button>
                  {queue.length > 1 && <button className="secondary-button" type="button" aria-keyshortcuts="s" disabled={saving} onClick={skip}><SkipForward size={16} aria-hidden="true" /> Skip <kbd aria-hidden="true">S</kbd></button>}
                </div>
              </>
            ) : (
              <form className="ob-checkup-fix" onSubmit={saveFix}>
                <div className="form-field">
                  <label htmlFor="checkup-wording">Corrected wording</label>
                  <textarea id="checkup-wording" autoFocus rows={4} minLength={3} maxLength={5000} required value={draft} onChange={(event) => setDraft(event.target.value)} />
                </div>
                <div className="ob-checkup-actions">
                  <button className="primary-button" type="submit" disabled={saving || wording.length < 3 || wording === current.knowledge.statement}>{saving ? "Saving…" : "Save correction"}</button>
                  <button className="secondary-button" type="button" disabled={saving} onClick={() => setDraft(null)}>Cancel</button>
                </div>
              </form>
            )}
          </div>
          <aside className="ob-checkup-source" aria-label="Source">
            <h3>{current.knowledge.source_title}</h3>
            <blockquote>{current.knowledge.source_excerpt}</blockquote>
            <a href={`#/${base}/sources?record=${encodeURIComponent(current.knowledge.source_id)}`}>Open the whole source</a>
          </aside>
        </article>
      ) : (
        <EmptyState icon={<CheckCircle2 />} title="Every fact is checked">Facts approved in bulk will appear here. Kept facts come back on Home when their review is due.</EmptyState>
      )}

      {retired.length > 0 && (
        <details className="history-disclosure ob-checkup-retired">
          <summary>Retired facts ({retired.length})</summary>
          <ul>
            {retired.map((item) => (
              <li key={item.id}>
                <span>{plainText(item.statement)}</span>
                <button className="secondary-button" type="button" disabled={saving} onClick={() => void restore(item)} aria-label={`Restore ${plainText(item.statement)}`}><RotateCcw size={15} aria-hidden="true" /> Restore</button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
