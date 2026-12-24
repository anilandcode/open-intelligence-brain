import { ReactNode, useCallback, useEffect, useState } from "react";
import { BookmarkCheck, Clock, RefreshCw, Sparkles, UserCheck } from "lucide-react";
import type { OwnerProfile, OwnerProfileEntry } from "./api";
import { useBrainClient } from "./client";
import { shortDate } from "./dates";
import { EmptyState, LoadingState } from "./LivePages";

type Props = {
  onOpenKnowledge: (id: string) => void;
  onNotice: (value: string) => void;
  onError: (value: string) => void;
};

const message = (error: unknown, fallback: string) =>
  error instanceof Error ? error.message : fallback;

function ProfileSection({
  id,
  title,
  subtitle,
  icon,
  entries,
  emptyText,
  onOpenKnowledge,
}: {
  id: string;
  title: string;
  subtitle: string;
  icon: ReactNode;
  entries: OwnerProfileEntry[];
  emptyText: string;
  onOpenKnowledge: (id: string) => void;
}) {
  return (
    <section className="panel-card memory-card" aria-labelledby={id}>
      <h2 id={id}>
        {icon} {title} <span>({entries.length})</span>
      </h2>
      <p className="section-sub">{subtitle}</p>
      {entries.length === 0 ? (
        <p className="section-sub">{emptyText}</p>
      ) : (
        <ul className="note-list">
          {entries.map((entry) => (
            <li key={entry.knowledge_id}>
              <div className="note-body">
                <p>{entry.text}</p>
                <small>
                  <span className="note-topic">{entry.type}</span>
                  <span>{entry.sensitivity}</span>
                  {entry.source_title && <span>{entry.source_title}</span>}
                  <span>
                    <Clock size={12} aria-hidden="true" /> Approved {shortDate(entry.approved_at)}
                  </span>
                  <button
                    type="button"
                    className="link-button"
                    onClick={() => onOpenKnowledge(entry.knowledge_id)}
                  >
                    Cite {entry.knowledge_id}
                  </button>
                </small>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Maintained owner profile built strictly from approved canonical knowledge. */
export function ProfileView({ onOpenKnowledge, onNotice, onError }: Props) {
  const client = useBrainClient();
  const [profile, setProfile] = useState<OwnerProfile | null>(null);
  const [rebuilding, setRebuilding] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let live = true;
    client
      .profile()
      .then((value) => {
        if (live) setProfile(value);
      })
      .catch((error) => {
        if (!live) return;
        onError(message(error, "Could not load the owner profile."));
        setProfile({
          workspace_id: "",
          owner_key: "workspace",
          static: [],
          dynamic: [],
          total_items: 0,
          version: 0,
          generator: "deterministic",
          built_at: new Date().toISOString(),
        });
      });
    return () => {
      live = false;
    };
  }, [client, onError, reload]);

  const rebuild = useCallback(async () => {
    setRebuilding(true);
    try {
      const updated = await client.rebuildProfile();
      setProfile(updated);
      onNotice(
        `Profile rebuilt (v${updated.version}, ${updated.total_items} ${updated.total_items === 1 ? "item" : "items"}).`
      );
      setReload((value) => value + 1);
    } catch (error) {
      onError(message(error, "Could not rebuild the owner profile."));
    } finally {
      setRebuilding(false);
    }
  }, [client, onError, onNotice]);

  if (!profile) return <LoadingState />;

  return (
    <div className="memory-view">
      <div className="panel-card memory-card">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem", flexWrap: "wrap" }}>
          <div>
            <h2>
              <UserCheck size={17} aria-hidden="true" /> Maintained profile
            </h2>
            <p className="section-sub">
              Built automatically from approved canonical knowledge. Expired and superseded items are excluded.
              {" · "}v{profile.version} ({profile.generator}) · updated {shortDate(profile.built_at)}
            </p>
          </div>
          <button
            type="button"
            className="secondary-button"
            onClick={rebuild}
            disabled={rebuilding}
          >
            <RefreshCw size={15} aria-hidden="true" /> {rebuilding ? "Rebuilding…" : "Rebuild profile"}
          </button>
        </div>
      </div>

      {profile.total_items === 0 ? (
        <EmptyState icon={<UserCheck />} title="No profile items yet">
          Approve canonical knowledge in Review to populate your static facts and dynamic context.
        </EmptyState>
      ) : (
        <>
          <ProfileSection
            id="profile-static-heading"
            title="Static"
            subtitle="Stable facts, preferences, principles, and long-term decisions."
            icon={<BookmarkCheck size={17} aria-hidden="true" />}
            entries={profile.static}
            emptyText="No static facts in your readable scope yet."
            onOpenKnowledge={onOpenKnowledge}
          />
          <ProfileSection
            id="profile-dynamic-heading"
            title="Dynamic"
            subtitle="Current projects, active focus, and time-sensitive context."
            icon={<Sparkles size={17} aria-hidden="true" />}
            entries={profile.dynamic}
            emptyText="No dynamic context in your readable scope yet."
            onOpenKnowledge={onOpenKnowledge}
          />
        </>
      )}
    </div>
  );
}
