// A div, not a header: the wizard's one banner is the column of its steps.
export function StepHead(props: { id: string; title: string; lead?: string }) {
  return (
    <div class="wiz-head">
      <h2 id={props.id}>{props.title}</h2>
      {props.lead !== undefined && <p>{props.lead}</p>}
    </div>
  );
}
