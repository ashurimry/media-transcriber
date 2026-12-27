import type { ReactNode } from "react";

interface Props {
  /** Shown as the tooltip and used as the accessible name. */
  label: string;
  /** When set, the action is disabled (greyed out) and this explains why in the tooltip. */
  disabledReason?: string;
  onClick?: () => void;
  /** Renders a download link instead of a button. */
  href?: string;
  children: ReactNode;
}

/**
 * An icon-only action with a tooltip.
 *
 * The tooltip lives on a wrapper <span> because disabled buttons do not reliably fire hover
 * events, and we want the "why is this disabled" hint to show for them too.
 */
export function ActionIcon({ label, disabledReason, onClick, href, children }: Props) {
  const disabled = disabledReason !== undefined;
  const tooltip = disabled ? disabledReason : label;

  return (
    <span className="tooltip" data-tooltip={tooltip}>
      {disabled ? (
        <button className="icon-action" disabled aria-label={`${label} (unavailable)`}>
          {children}
        </button>
      ) : href ? (
        <a className="icon-action" href={href} download aria-label={label}>
          {children}
        </a>
      ) : (
        <button className="icon-action" onClick={onClick} aria-label={label}>
          {children}
        </button>
      )}
    </span>
  );
}
