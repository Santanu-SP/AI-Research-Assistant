import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import React from 'react';
import { PreparingBadge, ProgressTrack, StatusPill } from '../components/documents/IngestionStatus';
import { SourceCard } from '../components/projects/SourceCard';
import { ingestionStep } from '../lib/ingestionProgress';
import { makeDocument, makeProcessingDocument } from './fixtures';

describe('file preparation status', () => {
  it('marks queued files separately from files being worked on', () => {
    expect(ingestionStep(makeDocument({ status: 'uploaded' })).tone).toBe('queued');
    expect(ingestionStep(makeProcessingDocument({ processingStage: 'reading' })).tone).toBe('working');
    expect(ingestionStep(makeProcessingDocument({ processingStage: null })).tone).toBe('working');
  });

  it('shows the step as a coloured pill and announces changes', () => {
    render(<StatusPill tone="working" label="Reading and splitting the file" live />);
    const pill = screen.getByRole('status');
    expect(pill).toHaveAttribute('data-tone', 'working');
    expect(pill).toHaveTextContent('Reading and splitting the file');
  });

  it('uses a moving bar when the share of work is unknown', () => {
    render(<ProgressTrack percent={null} label="Preparing a.pdf" />);
    const bar = screen.getByRole('progressbar', { name: 'Preparing a.pdf' });
    expect(bar).toHaveAttribute('data-indeterminate');
    expect(bar).not.toHaveAttribute('aria-valuenow');
  });

  it('shows a preparing badge only when something is preparing', () => {
    const { rerender, container } = render(<PreparingBadge count={2} />);
    expect(screen.getByText('2 preparing')).toBeInTheDocument();
    rerender(<PreparingBadge count={0} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('highlights a row that is still being prepared', () => {
    const { container } = render(<SourceCard document={makeDocument({ status: 'uploaded' })} />);
    const row = container.querySelector('.doc-row');
    expect(row).toHaveAttribute('data-state', 'preparing');
    expect(row).toHaveAttribute('data-tone', 'queued');
    expect(screen.getByRole('progressbar')).toBeInTheDocument();
  });
});
