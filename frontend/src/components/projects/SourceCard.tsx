import React from 'react';
import { Clock, FileText, Folder, Sparkles, Trash2, X } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Document } from '../../types/document';
import { isDocumentPending } from '../../services/documents.service';
import { ingestionStep } from '../../lib/ingestionProgress';
import { ProgressTrack, StatusPill } from '../documents/IngestionStatus';

interface SourceCardProps {
  document: Document;
  /** Opens a ready document. Files that are still being prepared can't be opened. */
  onOpen?: (document: Document) => void;
  onDelete?: (id: string) => void;
  /** Takes the document off a list (e.g. this research) without deleting the file. */
  onRemove?: (id: string) => void;
  onRetry?: (id: string) => void;
  isRetrying?: boolean;
  isDeleting?: boolean;
  isArchived?: boolean;
  /** Tighter row for side panels. */
  compact?: boolean;
  /** Show the project and research runs that use this file. */
  showUsage?: boolean;
}

const formatSize = (bytes: number): string => {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
};

const formatDate = (iso: string): string =>
  new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    year: new Date(iso).getFullYear() === new Date().getFullYear() ? undefined : 'numeric',
  }).format(new Date(iso));

const FileGlyph: React.FC<{
  type?: string;
  state: 'ready' | 'preparing' | 'failed';
  queued?: boolean;
  compact: boolean;
}> = ({ type, state, queued = false, compact }) => (
  <span
    className={`relative flex shrink-0 items-center justify-center rounded-md border ${
      compact ? 'h-8 w-7' : 'mt-0.5 h-9 w-8'
    } ${
      state === 'failed'
        ? 'border-danger-line bg-danger-soft text-danger'
        : state === 'preparing'
          ? queued
            ? 'border-warning-line bg-warning-soft text-warning'
            : 'border-info-line bg-info-soft text-info'
          : 'border-line bg-subtle text-ink-soft'
    }`}
    aria-hidden="true"
  >
    {state === 'preparing' ? (
      queued ? (
        <Clock className="h-4 w-4" strokeWidth={2} />
      ) : (
        <span className="status-spinner !h-3.5 !w-3.5" />
      )
    ) : (
      <FileText className="h-4 w-4" strokeWidth={1.75} />
    )}
    {type && state !== 'preparing' && (
      <span className="absolute -bottom-1.5 left-1/2 -translate-x-1/2 rounded-sm border border-line bg-panel px-1 font-mono text-[8.5px] font-medium uppercase leading-3 text-ink-soft">
        {type}
      </span>
    )}
  </span>
);

/**
 * One document in a list. Users only see three states: ready (opens in the
 * workspace), preparing (a coloured status pill and progress bar while the
 * server works on it)
 * and a plain failure with retry and remove.
 */
export const SourceCard: React.FC<SourceCardProps> = ({
  document,
  onOpen,
  onDelete,
  onRemove,
  onRetry,
  isRetrying = false,
  isDeleting = false,
  isArchived = false,
  compact = false,
  showUsage = false,
}) => {
  const displayName = document.title || document.name;
  const showFileName = !compact && document.title && document.title !== document.name;
  const state = document.status === 'failed' ? 'failed' : isDocumentPending(document) ? 'preparing' : 'ready';
  const canOpen = state === 'ready' && Boolean(onOpen);
  const step = ingestionStep(document);
  const canEdit = !isArchived && !isDeleting;

  const meta: string[] = [];
  if (document.pageCount && document.pageCount > 0) {
    const unit =
      document.type === 'pptx'
        ? ['slide', 'slides']
        : document.type === 'xlsx'
          ? ['sheet', 'sheets']
          : document.type === 'audio' || document.type === 'video' || document.type === 'youtube'
            ? ['segment', 'segments']
            : document.type === 'web' || document.type === 'html' || document.type === 'image'
              ? ['section', 'sections']
              : ['page', 'pages'];
    meta.push(`${document.pageCount} ${document.pageCount === 1 ? unit[0] : unit[1]}`);
  }
  meta.push(formatSize(document.size));
  if (!compact) meta.push(`Added ${formatDate(document.uploadedAt)}`);

  const name = (
    <>
      <span className={`block truncate font-medium leading-snug ${compact ? 'text-[13px]' : 'text-sm'} ${state === 'failed' ? 'text-ink-soft' : 'text-ink'}`}>
        {displayName}
      </span>
      {showFileName && <span className="mt-0.5 block truncate text-xs text-ink-muted">{document.name}</span>}
    </>
  );

  return (
    <div
      className={`doc-row group flex items-start gap-3 transition-colors ${compact ? 'px-3 py-2.5' : 'px-4 py-3.5 sm:px-5'} ${
        canOpen ? 'hover:bg-subtle/60' : ''
      } ${isDeleting ? 'opacity-50' : ''}`}
      data-document-id={document.id}
      data-state={state}
      data-tone={state === 'preparing' ? step.tone : undefined}
      aria-busy={state === 'preparing' || undefined}
    >
      <FileGlyph type={document.type} state={state} queued={step.tone === 'queued'} compact={compact} />

      <div className="min-w-0 flex-1">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            {canOpen ? (
              <button
                type="button"
                onClick={() => onOpen?.(document)}
                className="block w-full min-w-0 rounded-sm text-left after:absolute after:inset-0 focus-visible:outline-offset-2"
                aria-label={`Open ${displayName}`}
              >
                {name}
              </button>
            ) : (
              <div aria-disabled={state === 'preparing' || undefined}>{name}</div>
            )}
          </div>

          {onRemove && (
            <button
              type="button"
              aria-label={`Remove from this research: ${displayName}`}
              title="Remove from this research"
              onClick={() => onRemove(document.id)}
              className={`relative z-[1] flex shrink-0 cursor-pointer items-center justify-center rounded-md text-ink-muted transition-[opacity,color,background-color] hover:bg-subtle hover:text-ink focus-visible:opacity-100 ${
                compact ? 'h-7 w-7' : 'h-8 w-8'
              } opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100`}
            >
              <X className="h-4 w-4" />
            </button>
          )}

          {onDelete && canEdit && (
            <button
              type="button"
              aria-label={`Delete file: ${displayName}`}
              title="Delete"
              onClick={() => onDelete(document.id)}
              className={`relative z-[1] flex shrink-0 items-center justify-center rounded-md text-ink-muted transition-[opacity,color,background-color] hover:bg-danger-soft hover:text-danger focus-visible:opacity-100 ${
                compact ? 'h-7 w-7' : 'h-8 w-8'
              } ${state === 'failed' ? 'opacity-100' : 'opacity-0 group-hover:opacity-100 [@media(hover:none)]:opacity-100'}`}
            >
              <Trash2 className="h-4 w-4" />
            </button>
          )}
        </div>

        {state === 'preparing' ? (
          <div className="mt-1.5 space-y-2">
            <StatusPill tone={step.tone} label={step.label} live />
            <ProgressTrack percent={step.percent} tone={step.tone} label={`Preparing ${displayName}`} />
          </div>
        ) : state === 'failed' ? (
          <p className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-ink-soft">
            <StatusPill tone="failed" label="Couldn’t process this file." />
            {onRetry && canEdit && (
              <button
                type="button"
                onClick={() => onRetry(document.id)}
                disabled={isRetrying}
                className="relative z-[1] font-medium text-accent hover:underline disabled:opacity-60"
              >
                {isRetrying ? 'Trying again…' : 'Try again'}
              </button>
            )}
          </p>
        ) : (
          <p className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-ink-muted">
            {document.type && <span className="uppercase">{document.type}</span>}
            {meta.map((item) => (
              <React.Fragment key={item}>
                <span aria-hidden="true">·</span>
                <span className="tabular-nums">{item}</span>
              </React.Fragment>
            ))}
            {document.contentLevel === 'abstract' && (
              <>
                <span aria-hidden="true">·</span>
                <span className="rounded bg-subtle px-1.5 py-0.5 text-[10px] font-medium text-ink-soft">
                  Abstract only
                </span>
              </>
            )}
            {!compact && document.doi && (
              <>
                <span aria-hidden="true">·</span>
                <a
                  href={`https://doi.org/${document.doi}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="relative z-[1] text-accent hover:underline"
                >
                  DOI: {document.doi}
                </a>
              </>
            )}
          </p>
        )}
        {showUsage && <UsageTags document={document} />}
      </div>
    </div>
  );
};

const TAG_CLASS =
  'relative z-[1] inline-flex max-w-[14rem] items-center gap-1 rounded-md border border-line bg-subtle/70 px-1.5 py-0.5 text-[11px] text-ink-soft';

/** Where a file is used: its project and the research runs limited to it. */
const UsageTags: React.FC<{ document: Document }> = ({ document }) => {
  const usedIn = document.usedIn ?? [];
  const more = Math.max(0, (document.usedInCount ?? usedIn.length) - usedIn.length);
  if (!document.projectName && usedIn.length === 0) {
    return <p className="mt-1.5 text-[11px] text-ink-muted">Not used in any project or research yet</p>;
  }
  return (
    <ul className="mt-1.5 flex flex-wrap items-center gap-1.5" aria-label="Used in">
      {document.projectName && document.projectId && (
        <li>
          <Link to={`/projects/${document.projectId}`} className={`${TAG_CLASS} hover:text-ink`} title={`Project: ${document.projectName}`}>
            <Folder className="h-3 w-3 shrink-0" aria-hidden="true" />
            <span className="truncate">{document.projectName}</span>
          </Link>
        </li>
      )}
      {usedIn.map((run) => (
        <li key={run.id}>
          <Link to={`/research/${run.id}`} className={`${TAG_CLASS} hover:text-ink`} title={`Research: ${run.title}`}>
            <Sparkles className="h-3 w-3 shrink-0 text-accent" aria-hidden="true" />
            <span className="truncate">{run.title}</span>
          </Link>
        </li>
      ))}
      {more > 0 && <li className="text-[11px] text-ink-muted">+{more} more</li>}
    </ul>
  );
};
