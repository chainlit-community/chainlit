import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'sonner';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PDFViewer } from '@/components/Elements/PDF';

// A mutable ref the mocked Document component reads from at render time, so
// individual tests can control whether (and with what) onLoadSuccess fires,
// simulating the PDFDocumentProxy PDF.js hands back once a document loads.
const { mockPdfRef } = vi.hoisted(() => ({
  mockPdfRef: {
    current: null as null | {
      numPages: number;
      getData: () => Promise<Uint8Array>;
    }
  }
}));

vi.mock('react-pdf', () => ({
  Document: ({
    children,
    onLoadSuccess
  }: {
    children: React.ReactNode;
    onLoadSuccess?: (pdf: {
      numPages: number;
      getData: () => Promise<Uint8Array>;
    }) => void;
  }) => {
    if (mockPdfRef.current && onLoadSuccess) {
      onLoadSuccess(mockPdfRef.current);
    }
    return children;
  },
  Page: () => null,
  pdfjs: { GlobalWorkerOptions: {} }
}));

describe('PDFViewer download', () => {
  const clickSpy = vi.fn();
  let createdLinks: HTMLAnchorElement[];

  beforeEach(() => {
    createdLinks = [];
    mockPdfRef.current = null;
    const createElement = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag, options) => {
      const el = createElement(tag, options);
      if (tag === 'a') {
        (el as HTMLAnchorElement).click = clickSpy;
        createdLinks.push(el as HTMLAnchorElement);
      }
      return el;
    });
    URL.createObjectURL = vi.fn(() => 'blob:pdf');
    URL.revokeObjectURL = vi.fn();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(new Blob(['%PDF-1.4'])))
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    clickSpy.mockReset();
  });

  it('downloads cross-origin PDFs as a blob instead of navigating to them', async () => {
    const url = 'https://storage.example.com/threads/1/files/2';
    render(<PDFViewer url={url} name="report.pdf" persistentToolbar />);

    fireEvent.click(screen.getByTitle('Download PDF'));

    await waitFor(() => expect(clickSpy).toHaveBeenCalledTimes(1));
    expect(fetch).toHaveBeenCalledWith(url);
    expect(createdLinks.at(-1)?.href).toBe('blob:pdf');
    expect(createdLinks.at(-1)?.download).toBe('report.pdf');
  });

  it('leaves same-origin downloads to the native download attribute', () => {
    render(
      <PDFViewer url="/project/file/abc" name="report.pdf" persistentToolbar />
    );

    fireEvent.click(screen.getByTitle('Download PDF'));

    expect(fetch).not.toHaveBeenCalled();
  });

  it('downloads using the bytes PDF.js already loaded, without fetching', async () => {
    const url = 'https://storage.example.com/threads/1/files/2';
    const getData = vi.fn(async () => new Uint8Array([1, 2, 3]));
    mockPdfRef.current = { numPages: 1, getData };
    render(<PDFViewer url={url} name="report.pdf" persistentToolbar />);

    fireEvent.click(screen.getByTitle('Download PDF'));

    await waitFor(() => expect(clickSpy).toHaveBeenCalledTimes(1));
    expect(getData).toHaveBeenCalledTimes(1);
    expect(fetch).not.toHaveBeenCalled();
    expect(createdLinks.at(-1)?.href).toBe('blob:pdf');
    expect(createdLinks.at(-1)?.download).toBe('report.pdf');
  });

  it('falls back to opening the URL when the storage origin denies the fetch (CORS)', async () => {
    const url = 'https://storage.example.com/threads/1/files/2';
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch');
      })
    );
    const opened = { opener: window } as unknown as Window;
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(opened);
    const toastSpy = vi.spyOn(toast, 'error').mockImplementation(() => '');
    render(<PDFViewer url={url} name="report.pdf" persistentToolbar />);

    fireEvent.click(screen.getByTitle('Download PDF'));

    await waitFor(() => expect(openSpy).toHaveBeenCalledWith(url, '_blank'));
    expect(opened.opener).toBeNull();
    expect(toastSpy).not.toHaveBeenCalled();
    expect(clickSpy).not.toHaveBeenCalled();
  });

  it('reports the failure when a fallback open is also blocked (e.g. expired URL + popup blocker)', async () => {
    const url = 'https://storage.example.com/threads/1/files/2';
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(null, { status: 403 }))
    );
    const openSpy = vi.spyOn(window, 'open').mockReturnValue(null);
    const toastSpy = vi.spyOn(toast, 'error').mockImplementation(() => '');
    render(<PDFViewer url={url} name="report.pdf" persistentToolbar />);

    fireEvent.click(screen.getByTitle('Download PDF'));

    await waitFor(() => expect(openSpy).toHaveBeenCalled());
    expect(toastSpy).toHaveBeenCalledTimes(1);
    expect(clickSpy).not.toHaveBeenCalled();
  });
});
