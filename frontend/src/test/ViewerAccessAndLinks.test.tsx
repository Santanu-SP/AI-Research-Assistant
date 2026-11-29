// @vitest-environment jsdom
import React from 'react';
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { makeDocument } from './fixtures';

vi.mock('../app/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'u1', name: 'Reader', email: 'reader@example.com' } }),
}));

import { externalLinkFor, openDocumentOrLink } from '../lib/documentLinks';
import { SourcesPanel } from '../components/sources/SourcesPanel';

describe('Opening website and video sources', () => {
  afterEach(() => vi.restoreAllMocks());

  it('gives the original link for website and YouTube sources only', () => {
    expect(
      externalLinkFor({ type: 'web', sourceUrl: 'https://example.org/article', sourceUri: null } as never),
    ).toBe('https://example.org/article');
    expect(
      externalLinkFor({ type: 'youtube', sourceUrl: null, sourceUri: 'https://youtu.be/abc' } as never),
    ).toBe('https://youtu.be/abc');
    expect(externalLinkFor({ type: 'pdf', sourceUrl: 'https://example.org/a.pdf' } as never)).toBeNull();
    expect(externalLinkFor({ type: 'web', sourceUrl: 'javascript:alert(1)' } as never)).toBeNull();
    expect(externalLinkFor({ type: 'web', sourceUrl: '' } as never)).toBeNull();
  });

  it('opens a website in a new tab and sends files to the viewer', () => {
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(null);
    const showInViewer = vi.fn();
    const web = makeDocument({ type: 'web', sourceUrl: 'https://example.org/article' } as never);
    openDocumentOrLink(web, showInViewer);
    expect(openSpy).toHaveBeenCalledWith('https://example.org/article', '_blank', 'noopener,noreferrer');
    expect(showInViewer).not.toHaveBeenCalled();

    const pdf = makeDocument({ type: 'pdf' } as never);
    openDocumentOrLink(pdf, showInViewer);
    expect(showInViewer).toHaveBeenCalledWith(pdf);
    expect(openSpy).toHaveBeenCalledTimes(1);
  });
});

describe('Report notes for view-only members', () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => cleanup());

  const renderPanel = (notesReadOnly: boolean) =>
    render(
      <SourcesPanel
        reportId="rep-1"
        notesReadOnly={notesReadOnly}
        sources={[]}
        selectedSourceNumber={0}
        onSelectSource={vi.fn()}
      />,
    );

  it('shows notes but does not let a viewer change them', () => {
    window.localStorage.setItem('research-notes:u1:rep-1', 'Saved notes');
    renderPanel(true);
    fireEvent.click(screen.getByRole('button', { name: /Notes/ }));
    const box = screen.getByLabelText('Research notes');
    expect(box).toHaveValue('Saved notes');
    expect(box).toHaveAttribute('readonly');
    expect(screen.getByText('View only: notes cannot be edited')).toBeInTheDocument();
  });

  it('lets an owner or editor write notes', () => {
    renderPanel(false);
    fireEvent.click(screen.getByRole('button', { name: /Notes/ }));
    const box = screen.getByLabelText('Research notes');
    expect(box).not.toHaveAttribute('readonly');
    fireEvent.change(box, { target: { value: 'My idea' } });
    expect(window.localStorage.getItem('research-notes:u1:rep-1')).toBe('My idea');
  });
});
