import type { JSX } from "preact";

function Icon(props: { children: JSX.Element | JSX.Element[] }) {
  return (
    <svg
      class="icon"
      width="16"
      height="16"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      stroke-width="1.6"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {props.children}
    </svg>
  );
}

export const ChevronRightIcon = () => (
  <Icon>
    <path d="M6 3.5L10.5 8 6 12.5" />
  </Icon>
);

export const ChevronDownIcon = () => (
  <Icon>
    <path d="M3.5 6L8 10.5 12.5 6" />
  </Icon>
);

export const CheckIcon = () => (
  <Icon>
    <path d="M3 8.5l3 3 7-7" />
  </Icon>
);

export const CloseIcon = () => (
  <Icon>
    <path d="M4 4l8 8M12 4l-8 8" />
  </Icon>
);

export const FoldIcon = () => (
  <Icon>
    <path d="M4.7 4L8 7.3 11.3 4M4.7 8.7L8 12l3.3-3.3" />
  </Icon>
);

// The frame's six pages, and the glass on its Jump button.
export const TodayIcon = () => (
  <Icon>
    <circle cx="8" cy="8" r="2.6" />
    <path d="M8 1.5v1.8M8 12.7v1.8M1.5 8h1.8M12.7 8h1.8M3.4 3.4l1.3 1.3M11.3 11.3l1.3 1.3M3.4 12.6l1.3-1.3M11.3 4.7l1.3-1.3" />
  </Icon>
);

export const IssuesIcon = () => (
  <Icon>
    <path d="M2.5 4h11M2.5 8h11M2.5 12h7" />
  </Icon>
);

// A line down the page, and what happened beside it.
export const TimelineIcon = () => (
  <Icon>
    <path d="M3.5 2v12M6.5 4.5h5M6.5 8h7M6.5 11.5h4" />
  </Icon>
);

export const HostsIcon = () => (
  <Icon>
    <rect x="2" y="2.5" width="12" height="4.5" rx="1.2" />
    <rect x="2" y="9" width="12" height="4.5" rx="1.2" />
    <path d="M4.6 4.8h.1M4.6 11.3h.1" />
  </Icon>
);

export const LogsIcon = () => (
  <Icon>
    <path d="M3 3.5h10M3 6.5h6M3 9.5h10M3 12.5h4" />
  </Icon>
);

export const TuningIcon = () => (
  <Icon>
    <path d="M2.5 4.5h6M11.5 4.5h2M2.5 11.5h2M7.5 11.5h6" />
    <circle cx="10" cy="4.5" r="1.5" />
    <circle cx="6" cy="11.5" r="1.5" />
  </Icon>
);

// A hub: a centre and the ring of what it watches.
export const SettingsIcon = () => (
  <Icon>
    <circle cx="8" cy="8" r="1.9" />
    <circle
      cx="8"
      cy="8"
      r="5"
      stroke-width="2.6"
      stroke-dasharray="2.2 1.73"
      stroke-linecap="butt"
    />
  </Icon>
);

export const ClockIcon = () => (
  <Icon>
    <circle cx="8" cy="8" r="6" />
    <path d="M8 4.7V8l2 1.4" />
  </Icon>
);

export const BellIcon = () => (
  <Icon>
    <path d="M4 10.7V7.3a4 4 0 0 1 8 0v3.4l1 1.3H3zM6.7 14h2.6" />
  </Icon>
);

// Something of a host's was changed, and a container was.
export const ChangeIcon = () => (
  <Icon>
    <path d="M8 2l6 6-6 6-6-6z" />
  </Icon>
);

export const ContainerIcon = () => (
  <Icon>
    <path d="M8 2l5.3 3v6L8 14l-5.3-3V5zM2.7 5L8 8l5.3-3M8 8v6" />
  </Icon>
);

export const CopyIcon = () => (
  <Icon>
    <rect x="6" y="6" width="7.5" height="7.5" rx="1.4" />
    <path d="M3.3 10V4a1.4 1.4 0 0 1 1.4-1.4H10" />
  </Icon>
);

export const SearchIcon = () => (
  <Icon>
    <circle cx="7" cy="7" r="4.2" />
    <path d="m10.2 10.2 3.3 3.3" />
  </Icon>
);

export const PreviousIcon = () => (
  <Icon>
    <path d="M10 3.5L5.5 8 10 12.5" />
  </Icon>
);

export const ZoomOutIcon = () => (
  <Icon>
    <path d="M3.5 8h9" />
  </Icon>
);

export const PlusIcon = () => (
  <Icon>
    <path d="M8 3.5v9M3.5 8h9" />
  </Icon>
);

// Beside ZoomOutIcon, on the timeline's lanes.
export const ZoomInIcon = PlusIcon;

export const FilterIcon = () => (
  <Icon>
    <path d="M2.7 2.7h10.6l-4 5.3v4l-2.6-1.3V8z" />
  </Icon>
);

export const MoreIcon = () => (
  <Icon>
    <path d="M3.5 8h.01M8 8h.01M12.5 8h.01" stroke-width="2.4" />
  </Icon>
);

export const AskIcon = () => (
  <Icon>
    <path d="M2.7 2.7h10.6V10H6l-3.3 2.7z" />
  </Icon>
);

// Which way a column is sorted.
export const SortIcon = (props: { up: boolean }) => (
  <Icon>
    <path d={props.up ? "M8 13V3M4 7l4-4 4 4" : "M8 3v10M4 9l4 4 4-4"} />
  </Icon>
);
