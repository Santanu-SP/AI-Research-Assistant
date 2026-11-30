import React from 'react';
import { AlertCircle, Check, Clock } from 'lucide-react';

/**
 * Shared look for a file's preparation state, so the upload dialog, the
 * research files panel, the library and project sources all read the same.
 *
 * queued   – uploaded, waiting for the server to pick it up (amber)
 * working  – being read, split, made searchable or saved (blue, pulsing dot)
 * ready    – done (green)
 * failed   – couldn't be prepared (red)
 * neutral  – anything else, e.g. not uploaded yet or already added
 */
export type StatusTone = 'queued' | 'working' | 'ready' | 'failed' | 'neutral';

interface StatusPillProps {
  tone: StatusTone;
  label: string;
  className?: string;
  /** Announce changes to screen readers. Leave off when a parent region already does. */
  live?: boolean;
}

const ToneIcon: React.FC<{ tone: StatusTone }> = ({ tone }) => {
  switch (tone) {
    case 'working':
      return <span className="status-dot" aria-hidden="true" />;
    case 'queued':
      return <Clock className="h-3 w-3 shrink-0" strokeWidth={2.25} aria-hidden="true" />;
    case 'ready':
      return <Check className="h-3 w-3 shrink-0" strokeWidth={2.5} aria-hidden="true" />;
    case 'failed':
      return <AlertCircle className="h-3 w-3 shrink-0" strokeWidth={2.25} aria-hidden="true" />;
    default:
      return null;
  }
};

export const StatusPill: React.FC<StatusPillProps> = ({ tone, label, className = '', live = false }) => (
  <span
    className={`status-pill ${className}`}
    data-tone={tone}
    title={label}
    {...(live ? { role: 'status', 'aria-live': 'polite' as const } : {})}
  >
    <ToneIcon tone={tone} />
    <span className="truncate">{label}</span>
  </span>
);

interface ProgressTrackProps {
  /** 0-100 when known; null shows a moving bar instead. */
  percent: number | null;
  /** Accessible name, e.g. "Preparing report.pdf". */
  label: string;
  tone?: 'queued' | 'working';
  className?: string;
}

/** A thin bar under a row that is still being prepared. */
export const ProgressTrack: React.FC<ProgressTrackProps> = ({ percent, label, tone = 'working', className = '' }) =>
  percent === null ? (
    <span className={`progress-track ${className}`} data-tone={tone} data-indeterminate="" role="progressbar" aria-label={label}>
      <span className="progress-fill" />
    </span>
  ) : (
    <span
      className={`progress-track ${className}`}
      data-tone={tone}
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
    >
      <span className="progress-fill" style={{ width: `${Math.max(4, percent)}%` }} />
    </span>
  );

/** "2 preparing" for panel headers: a small pill with a spinner. */
export const PreparingBadge: React.FC<{ count: number; className?: string }> = ({ count, className = '' }) =>
  count > 0 ? (
    <span className={`status-pill shrink-0 ${className}`} data-tone="working">
      <span className="status-spinner" aria-hidden="true" />
      <span className="tabular-nums">{count} preparing</span>
    </span>
  ) : null;
