export function EvidenceCitation({index, title, excerpt, knowledgeId, href, id, onReturn}: {
  index: number; title: string; excerpt: string; knowledgeId?: string; href?: string;
  id?: string; onReturn?: () => void;
}) {
  return (
    <details className="evidence-citation" id={id}>
      <summary><span>{index}</span>{title}</summary>
      <blockquote>{excerpt}</blockquote>
      {knowledgeId && <code>{knowledgeId}</code>}
      {href && <a href={href}>Inspect original source</a>}
      {onReturn && <button className="secondary-button" type="button" onClick={onReturn}>Back to answer</button>}
    </details>
  );
}
