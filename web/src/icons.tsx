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

export const CheckIcon = () => (
  <Icon>
    <path d="M3 8.5l3 3 7-7" />
  </Icon>
);

export const ExternalIcon = () => (
  <Icon>
    <path d="M9 2.5h4.5V7M13.5 2.5L7.5 8.5" />
    <path d="M11.5 9.5v3a1 1 0 0 1-1 1h-7a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1h3" />
  </Icon>
);

export const ClockIcon = () => (
  <Icon>
    <circle cx="8" cy="8" r="6" />
    <path d="M8 5v3l2 1.5" />
  </Icon>
);

export const BarsIcon = () => (
  <Icon>
    <path d="M2 12h3V7H2zM6.5 12h3V3h-3zM11 12h3V9h-3z" />
  </Icon>
);

export const EyeIcon = () => (
  <Icon>
    <path d="M2 8c1.6-3 3.6-4.5 6-4.5S12.4 5 14 8c-1.6 3-3.6 4.5-6 4.5S3.6 11 2 8z" />
    <circle cx="8" cy="8" r="1.8" />
  </Icon>
);

export const BellOffIcon = () => (
  <Icon>
    <path d="M5 6.5a3 3 0 016 0c0 3 1.5 4 1.5 4h-9S5 9.5 5 6.5zM7 13h2M2.5 2.5l11 11" />
  </Icon>
);

export const BanIcon = () => (
  <Icon>
    <circle cx="8" cy="8" r="5.5" />
    <path d="M4.2 11.8l7.6-7.6" />
  </Icon>
);

export const CopyIcon = () => (
  <Icon>
    <rect x="5" y="5" width="8" height="8" rx="1.5" />
    <path d="M3 10.5V4a1 1 0 011-1h6.5" />
  </Icon>
);

// An arrow turning back, for taking a resolution back.
export const UndoIcon = () => (
  <Icon>
    <path d="M5.5 3.5L2.5 6.5l3 3" />
    <path d="M2.5 6.5H9.5a3.5 3.5 0 010 7H7" />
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

export const SearchIcon = () => (
  <Icon>
    <circle cx="7" cy="7" r="4.2" />
    <path d="m10.2 10.2 3.3 3.3" />
  </Icon>
);
