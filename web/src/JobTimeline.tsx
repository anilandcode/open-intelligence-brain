import { useEffect, useState } from "react";
import { History } from "lucide-react";
import type { TimelineClock, TimelineEvent } from "./api";
import { useBrainClient } from "./client";

const labels: Record<TimelineEvent["event_type"], string> = {
  job_created: "Job created", handoff: "Handoff", checkpoint: "Checkpoint", source: "Source",
  transcript: "Transcript", approval: "Approval", turn: "Turn", tool_call: "Tool call",
};

function timeLabel(value: string) {
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function JobTimeline({ id, route, version }: { id: string; route: string; version: number }) {
  const client = useBrainClient();
  const [clock, setClock] = useState<TimelineClock>("occurred_at");
  const [retry, setRetry] = useState(0);
  const [result, setResult] = useState<{ request: string; events?: TimelineEvent[]; failed?: boolean }>();
  const request = `${id}:${version}:${clock}:${retry}`;
  const current = result?.request === request ? result : undefined;

  useEffect(() => {
    let active = true;
    client.timeline({ job_id: id, clock }).then(events => {
      if (active) setResult({ request, events });
    }, () => {
      if (active) setResult({ request, failed: true });
    });
    return () => { active = false; };
  }, [client, id, clock, request]);

  return <section className="job-timeline" aria-labelledby="job-timeline-title">
    <div className="job-timeline-header">
      <div>
        <h4 id="job-timeline-title"><History size={16} aria-hidden="true" /> Job Timeline</h4>
        <p className="section-sub">When work happened and when Brain recorded it.</p>
      </div>
      <label className="run-field">Order by
        <select value={clock} onChange={event => setClock(event.target.value as TimelineClock)}>
          <option value="occurred_at">Occurred time</option>
          <option value="recorded_at">Recorded time</option>
        </select>
      </label>
    </div>
    {!current && <p role="status">Loading timeline…</p>}
    {current?.failed && <p role="alert">Couldn’t load the timeline. <button type="button" className="link-button" onClick={() => setRetry(value => value + 1)}>Retry timeline</button></p>}
    {current?.events?.length === 0 && <p className="section-sub">No timeline events yet.</p>}
    {current?.events && current.events.length > 0 && <ol className="timeline-events">
      {current.events.map(event => <li key={event.id}>
        <div className="timeline-event-meta">
          <span className="run-state">{labels[event.event_type]}</span>
          <span>{[event.client, event.actor].filter(Boolean).join(" · ")}</span>
        </div>
        <p className="job-text">{event.summary}</p>
        <dl className="timeline-clocks">
          <div><dt>Occurred</dt><dd><time dateTime={event.occurred_at}>{timeLabel(event.occurred_at)}</time></dd></div>
          <div><dt>Recorded</dt><dd><time dateTime={event.recorded_at}>{timeLabel(event.recorded_at)}</time></dd></div>
        </dl>
        {event.source_excerpt && <blockquote>{event.source_excerpt}</blockquote>}
        <div className="timeline-links">
          {event.source_id && <a href={`#/${route}/sources?record=${encodeURIComponent(event.source_id)}`}>Original source</a>}
          {event.knowledge_id && event.revision_id && <a href={`#/${route}/brain?record=${encodeURIComponent(event.knowledge_id)}`}>Revision history</a>}
        </div>
      </li>)}
    </ol>}
  </section>;
}
