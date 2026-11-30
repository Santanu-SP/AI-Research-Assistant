import React, { useCallback, useState } from 'react';
import { FolderUp, Globe, Search, Upload, X } from 'lucide-react';
import { ResearchProject } from '../../types/project';
import { Document } from '../../types/document';
import { SourceCard } from './SourceCard';
import { ProjectUploadModal } from './ProjectUploadModal';
import { SourceDiscoveryDialog } from '../documents/SourceDiscoveryDialog';
import { DocumentViewer } from '../documents/DocumentViewer';
import { EmptyState } from '../common/EmptyState';
import { ErrorState } from '../common/ErrorState';
import { LoadingState } from '../common/LoadingState';
import { PrimaryButton } from '../common/PrimaryButton';
import { useDocumentLibrary } from '../../hooks/useDocumentLibrary';
import { useDocumentActions } from '../../hooks/useDocumentActions';
import { useToast } from '../../app/ToastContext';
import { PreparingBadge } from '../documents/IngestionStatus';

interface ProjectSourcesPanelProps {
  project: ResearchProject;
  isArchived: boolean;
  readOnly?: boolean;
  onActivity?: (activity: 'idle' | 'uploading') => void;
}

/** The project's Documents tab: every document that belongs to this project. */
export const ProjectSourcesPanel: React.FC<ProjectSourcesPanelProps> = ({
  project,
  isArchived,
  readOnly = false,
  onActivity,
}) => {
  const { addToast } = useToast();
  const [searchQuery, setSearchQuery] = useState('');
  const [isUploadOpen, setIsUploadOpen] = useState(false);
  const [isDiscoverOpen, setIsDiscoverOpen] = useState(false);
  const { documents, total, isLoading, error, readyCount, preparingCount, refreshPaused, reload } =
    useDocumentLibrary({ projectId: project.id }, searchQuery);
  const actions = useDocumentActions(reload);
  const searching = Boolean(searchQuery.trim());
  const isReadOnly = isArchived || readOnly;

  const handleUploaded = useCallback(
    (doc: Document) => {
      reload();
      addToast({ type: 'success', title: 'Uploaded', description: `${doc.name} will be ready in a moment.` });
    },
    [reload, addToast],
  );

  const handleDiscovered = useCallback(
    (docs: Document[]) => {
      reload();
      if (docs.length > 0) {
        addToast({
          type: 'success',
          title: 'Sources added',
          description: `Added ${docs.length} trusted source${docs.length === 1 ? '' : 's'} to this project.`,
        });
      }
    },
    [reload, addToast],
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        <div className="relative w-full sm:max-w-xs">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-muted" />
          <input
            type="search"
            aria-label="Search files"
            id="sources-search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search files"
            className="field h-9 pl-9 pr-8 text-[13px]"
          />
          {searchQuery && (
            <button
              type="button"
              aria-label="Clear search"
              onClick={() => setSearchQuery('')}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-ink-muted hover:text-ink"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>

        {!isLoading && !error && total > 0 && (
          <p
            className="flex items-center gap-2 text-xs tabular-nums text-ink-muted sm:ml-1"
            role="status"
            aria-live="polite"
          >
            {searching ? (
              `${total} match${total === 1 ? '' : 'es'}`
            ) : (
              <>
                <span>{`${total} file${total === 1 ? '' : 's'}`}</span>
                <PreparingBadge count={preparingCount} />
              </>
            )}
          </p>
        )}

        {!isReadOnly && (
          <div className="flex items-center gap-2 sm:ml-auto">
            <PrimaryButton
              variant="outline"
              id="discover-sources-btn"
              onClick={() => {
                onActivity?.('uploading');
                setIsDiscoverOpen(true);
              }}
            >
              <Globe className="h-4 w-4" />
              Discover
            </PrimaryButton>
            <PrimaryButton
              id="upload-document-btn"
              onClick={() => {
                onActivity?.('uploading');
                setIsUploadOpen(true);
              }}
            >
              <Upload className="h-4 w-4" />
              Upload
            </PrimaryButton>
          </div>
        )}
      </div>

      {isLoading ? (
        <LoadingState rows={3} />
      ) : error ? (
        <ErrorState title="Couldn’t load files" message={error} onRetry={reload} />
      ) : documents.length === 0 && searching ? (
        <EmptyState
          icon={Search}
          title="No matching files"
          description="Try a different search."
          primaryActionLabel="Clear search"
          onPrimaryAction={() => setSearchQuery('')}
        />
      ) : documents.length === 0 ? (
        <EmptyState
          icon={FolderUp}
          title="No files yet"
          description={
            isArchived
              ? 'This project is archived, so files can’t be added.'
              : isReadOnly
                ? 'View-only access: only editors or the owner can upload or discover files here.'
                : 'Upload files or discover trusted papers and articles from OpenAlex, Crossref, arXiv, and Wikipedia. Questions in this project are answered only from these files.'
          }
          primaryActionLabel={isReadOnly ? undefined : 'Upload a file'}
          onPrimaryAction={
            isReadOnly
              ? undefined
              : () => {
                  onActivity?.('uploading');
                  setIsUploadOpen(true);
                }
          }
          secondaryActionLabel={isReadOnly ? undefined : 'Discover trusted sources'}
          onSecondaryAction={
            isReadOnly
              ? undefined
              : () => {
                  onActivity?.('uploading');
                  setIsDiscoverOpen(true);
                }
          }
        />
      ) : (
        <div
          role="list"
          aria-label="Project files"
          className="divide-y divide-line overflow-hidden rounded-lg border border-line bg-panel shadow-xs"
        >
          {documents.map((doc) => (
            <div key={doc.id} role="listitem">
              <SourceCard
                document={doc}
                onOpen={actions.open}
                onDelete={!isReadOnly ? actions.remove : undefined}
                onRetry={!isReadOnly ? actions.retry : undefined}
                isRetrying={actions.retryingId === doc.id}
                isDeleting={actions.deletingId === doc.id}
                isArchived={isReadOnly}
              />
            </div>
          ))}
        </div>
      )}

      {refreshPaused && (
        <p className="text-xs text-ink-muted">
          Some files are taking a little longer.{' '}
          <button type="button" onClick={reload} className="font-medium text-ink-soft underline hover:text-ink">
            Refresh
          </button>
        </p>
      )}

      {readyCount === 0 && preparingCount > 0 && !searching && (
        <p className="sr-only" role="status">
          Your files will be ready in a moment.
        </p>
      )}

      <ProjectUploadModal
        isOpen={isUploadOpen}
        projectId={project.id}
        onClose={() => {
          setIsUploadOpen(false);
          onActivity?.('idle');
        }}
        onUploaded={handleUploaded}
      />
      <SourceDiscoveryDialog
        isOpen={isDiscoverOpen}
        projectId={project.id}
        onClose={() => {
          setIsDiscoverOpen(false);
          onActivity?.('idle');
        }}
        onImported={handleDiscovered}
      />
      {actions.viewing && <DocumentViewer document={actions.viewing} onClose={actions.close} />}
    </div>
  );
};
