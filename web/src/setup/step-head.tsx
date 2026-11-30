export function StepHead(props: { id: string; title: string; lead?: string }) {
  return (
    <header>
      <h2 id={props.id}>{props.title}</h2>
      {props.lead !== undefined && <p>{props.lead}</p>}
    </header>
  );
}
