import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, Link, useLocation } from 'react-router-dom';
import { TopBar } from '../components/layout/TopBar';
import { ResearchComposer } from '../components/research/ResearchComposer';
import { ErrorState } from '../components/common/ErrorState';
import {
  getResearchErrorMessage,
  researchIdFromError,
  researchService,
} from '../services/research.service';
import { FolderOpen, History } from 'lucide-react';
import { shortcutLabel } from '../lib/shortcuts';
import { ResearchDepth } from '../types/research';
import { DiscoveryScope } from '../types/discovery';
import { ResearchDocumentsPanel } from '../components/documents/ResearchDocumentsPanel';
import { useDocumentLibrary } from '../hooks/useDocumentLibrary';
import { documentsBlockedReason } from '../lib/researchDocuments';
import { ApiError } from '../services/api';
import { Document } from '../types/document';
import { getDiscoveryErrorMessage } from '../services/discovery.service';
import {
  loadNewResearchFindOnline,
  loadNewResearchScope,
  saveNewResearchFindOnline,
  saveNewResearchScope,
} from '../lib/projectDiscovery';

const ALL_DOCUMENTS = { all: true } as const;

const apiErrorCode = (error: unknown): string | null => {
  if (!(error instanceof ApiError)) return null;
  const code = (error.data as { error?: { code?: unknown } } | null)?.error?.code;
  return typeof code === 'string' ? code : null;
};

const TIP_CLASS =
  'group flex h-full w-full flex-col rounded-lg border border-line bg-panel/80 p-4 text-left shadow-xs transition-[border-color,box-shadow] duration-200 hover:border-line-strong hover:shadow-sm';

/** Opens the sidebar search the same way the keyboard shortcut does. */
const focusResearchSearch = () =>
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, metaKey: true }));

export const NewResearch: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const library = useDocumentLibrary(ALL_DOCUMENTS);
  // A new research starts with no documents; the user adds the ones to ask about.
  const [attachedIds, setAttachedIds] = useState<string[]>([]);
  const [knownDocs, setKnownDocs] = useState<Record<string, Document>>({});
  const [promptDraft, setPromptDraft] = useState('');
  const [autoDiscover, setAutoDiscover] = useState(loadNewResearchFindOnline);
  const [discoveryScope, setDiscoveryScope] = useState<DiscoveryScope>(loadNewResearchScope);
  // Set synchronously so a double click or Ctrl+Enter pressed twice can't
  // send the same question before React re-renders the disabled button.
  const submitting = useRef(false);
  const [filesHighlight, setFilesHighlight] = useState(0);

  useEffect(() => {
    setCreateError(null);
    setAttachedIds([]);
    setKnownDocs({});
    setPromptDraft('');
    setAutoDiscover(loadNewResearchFindOnline());
    setDiscoveryScope(loadNewResearchScope());
  }, [location.key]);

  const attachedDocuments = useMemo(() => {
    const byId = new Map(library.documents.map((doc) => [doc.id, doc]));
    return attachedIds
      .map((id) => byId.get(id) ?? knownDocs[id])
      .filter((doc): doc is Document => Boolean(doc));
  }, [attachedIds, library.documents, knownDocs]);
  const blockedReason =
    attachedIds.length === 0 && autoDiscover
      ? null
      : documentsBlockedReason(attachedDocuments, attachedIds.length);

  const handleStartResearch = async (payload: {
    question: string;
    depth: ResearchDepth;
    preferredProvider?: string | null;
    modelOverride?: string | null;
    localFallbackEnabled?: boolean;
  }) => {
    if (submitting.current || blockedReason) return;
    submitting.current = true;
    setIsSubmitting(true);
    setCreateError(null);
    // Finding sources online can take minutes, so it always runs as a
    // background job with a progress page, whatever the effort level.
    const discovering = attachedIds.length === 0 && autoDiscover;
    const requestExtras = {
      ...(attachedIds.length > 0
        ? { documentIds: attachedIds }
        : autoDiscover
          ? { autoDiscover: true, discoveryScope }
          : { documentIds: attachedIds }),
      ...(payload.preferredProvider ? { preferredProvider: payload.preferredProvider } : {}),
      ...(payload.modelOverride ? { modelOverride: payload.modelOverride } : {}),
      ...(payload.localFallbackEnabled !== undefined
        ? { localFallbackEnabled: payload.localFallbackEnabled }
        : {}),
    };
    try {
      if (payload.depth === 'quick' && !discovering) {
        const response = await researchService.queryResearch({
          query: payload.question,
          researchDepth: payload.depth,
          ...requestExtras,
        });
        navigate(`/research/${response.researchId}`);
        return;
      }
      const research = await researchService.startResearchJob({
        query: payload.question,
        researchDepth: payload.depth,
        ...requestExtras,
      });
      navigate(`/research/${research.id}/progress`);
    } catch (error) {
      // The server tells us which run the failed (or already running)
      // question belongs to. Open it, where "Try again" reuses the same
      // item instead of adding another copy to the history.
      const researchId = researchIdFromError(error);
      if (researchId) {
        navigate(`/research/${researchId}/progress`);
        return;
      }
      setCreateError(
        apiErrorCode(error) === 'document_not_found'
          ? 'One of the picked files no longer exists. Remove it and try again.'
          : apiErrorCode(error) === 'no_discoverable_sources' || apiErrorCode(error) === 'discovery_disabled'
            ? getDiscoveryErrorMessage(error, 'Research could not discover external sources.')
            : getResearchErrorMessage(error, 'Research could not be started. Please try again.')
      );
    } finally {
      submitting.current = false;
      setIsSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen flex flex-col">
      <TopBar
        breadcrumbs={<span className="font-medium text-ink">New research</span>}
      />

      <main className="flex-1 px-4 pb-16 pt-14 sm:px-6 lg:px-10">
        <div className="mx-auto grid max-w-5xl items-start gap-8 py-10 sm:pb-14 sm:pt-[9vh] lg:grid-cols-[minmax(0,1fr)_300px]">
          {/* On small screens the documents panel sits right under the composer, before the tips. */}
          <div className="contents lg:block lg:min-w-0">
            <div className="order-1 min-w-0 lg:order-none">
              <div className="mb-6">
                <h1 className="font-serif text-[28px] leading-tight tracking-[-0.01em] text-ink sm:text-[34px]">
                  What do you want to find out?
                </h1>
                <p className="mt-2 max-w-xl text-sm leading-relaxed text-ink-soft">
                  Answers come only from the files you add for this research, and each claim
                  links to the passage it came from.
                </p>
              </div>

              <ResearchComposer
                key={location.key}
                onPromptChange={setPromptDraft}
                onStartResearch={handleStartResearch}
                isLoading={isSubmitting}
                blockedReason={blockedReason}
                onBlockedAttempt={() => setFilesHighlight((n) => n + 1)}
              />
              {createError ? (
                <div className="mt-3">
                  <ErrorState title="Research could not be started" message={createError} />
                </div>
              ) : null}
            </div>
              <ul className="order-3 grid min-w-0 gap-3 sm:grid-cols-2 lg:order-none lg:mt-8">
                <li>
                  <Link to="/projects" className={TIP_CLASS}>
                    <FolderOpen className="h-4 w-4 text-accent" strokeWidth={1.75} />
                    <span className="mt-3 text-[13px] font-medium text-ink">Keep a topic scoped</span>
                    <span className="mt-1 text-xs leading-relaxed text-ink-muted">
                      Ask inside a project to use just that project’s files.
                    </span>
                  </Link>
                </li>
                <li>
                  <button type="button" onClick={focusResearchSearch} className={TIP_CLASS}>
                    <History className="h-4 w-4 text-accent" strokeWidth={1.75} />
                    <span className="mt-3 text-[13px] font-medium text-ink">Find past research</span>
                    <span className="mt-1 text-xs leading-relaxed text-ink-muted">
                      Everything you ask is listed in the sidebar, with search.
                      <span className="hidden sm:inline"> Press {shortcutLabel('K')} to jump to it.</span>
                    </span>
                  </button>
                </li>
              </ul>
            </div>

            <ResearchDocumentsPanel
              library={library}
              attachedIds={attachedIds}
              highlightSignal={filesHighlight}
              onChange={(ids) => {
                setAttachedIds(ids);
                setCreateError(null);
              }}
              onDocumentsResolved={(docs) =>
                setKnownDocs((prev) => {
                  const next = { ...prev };
                  for (const doc of docs) next[doc.id] = doc;
                  return next;
                })
              }
              discoveryInitialQuery={promptDraft}
              autoDiscover={autoDiscover}
              onAutoDiscoverChange={(enabled) => {
                setAutoDiscover(enabled);
                saveNewResearchFindOnline(enabled);
                setCreateError(null);
              }}
              discoveryScope={discoveryScope}
              onDiscoveryScopeChange={(scope) => {
                setDiscoveryScope(scope);
                saveNewResearchScope(scope);
              }}
              className="order-2 min-w-0 lg:order-none lg:sticky lg:top-20 lg:mt-[7.5rem] lg:max-h-[calc(100vh-7rem)]"
            />
          </div>
      </main>
    </div>
  );
};
