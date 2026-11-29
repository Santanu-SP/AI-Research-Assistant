import type { Document } from '../types/document';

/**
 * Website and YouTube sources (including papers found online where only the
 * abstract could be read) have no file to show in the viewer, so they open
 * at their original address instead.
 */
export const externalLinkFor = (doc: Pick<Document, 'type' | 'sourceUrl' | 'sourceUri'>): string | null => {
  if (doc.type !== 'web' && doc.type !== 'youtube') return null;
  const candidate = (doc.sourceUrl || doc.sourceUri || '').trim();
  if (!candidate) return null;
  try {
    const parsed = new URL(candidate);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.toString() : null;
  } catch {
    return null;
  }
};

/** Opens a link source in a new tab, or hands any other file to the viewer. */
export const openDocumentOrLink = (doc: Document, showInViewer: (doc: Document) => void): void => {
  const link = externalLinkFor(doc);
  if (link) {
    window.open(link, '_blank', 'noopener,noreferrer');
    return;
  }
  showInViewer(doc);
};
