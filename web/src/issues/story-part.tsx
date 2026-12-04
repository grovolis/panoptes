import { Link } from "../router";

// Said of an issue that is one of a story, wherever it is shown alone.
export function StoryPart(props: {
  story: { id: number; shown: number; title: string } | null | undefined;
  class?: string;
}) {
  const { story } = props;
  if (story === null || story === undefined || story.shown < 2) return null;
  return (
    <p class={props.class ?? "il-part"}>
      {`One of ${String(story.shown)} issues that began together: ${story.title}. `}
      <Link href={`/issues?story=${String(story.id)}`}>Read the story</Link>
    </p>
  );
}
