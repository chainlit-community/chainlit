import { getSafeElementUrl } from '@/lib/safeElementUrl';
import {
  ChevronLeft,
  ChevronRight,
  Download,
  Maximize2,
  Printer,
  X,
  ZoomIn,
  ZoomOut
} from 'lucide-react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import { useEffect, useRef, useState } from 'react';
import { Document, Page, pdfjs } from 'react-pdf';
import { toast } from 'sonner';

import { Attachment } from '@/components/chat/MessageComposer/Attachment';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogOverlay,
  DialogPortal,
  DialogTitle
} from '@/components/ui/dialog';

import { type IPdfElement } from 'client-types/';

import 'react-pdf/dist/Page/AnnotationLayer.css';
import 'react-pdf/dist/Page/TextLayer.css';

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

interface PDFViewerProps {
  url: string;
  name?: string;
  className?: string;
  startPage?: number;
  persistentToolbar?: boolean;
}

export function PDFViewer({
  url,
  name,
  className,
  startPage = 1,
  persistentToolbar = false
}: PDFViewerProps) {
  const [numPages, setNumPages] = useState<number>();
  const [pageNumber, setPageNumber] = useState(Math.max(1, startPage || 1));
  const [scale, setScale] = useState(1.0);
  const [isHovered, setIsHovered] = useState(false);
  // The PDF.js document PDF.js already loaded to render pages, kept so the
  // download button can reuse its bytes instead of a second request.
  const pdfRef = useRef<PDFDocumentProxy | null>(null);

  function onDocumentLoadSuccess(pdf: PDFDocumentProxy) {
    pdfRef.current = pdf;
    setNumPages(pdf.numPages);
    setPageNumber(
      startPage && startPage >= 1 && startPage <= pdf.numPages ? startPage : 1
    );
  }

  const zoomIn = (e: React.MouseEvent) => {
    e.stopPropagation();
    setScale((prev) => Math.min(prev + 0.25, 3));
  };
  const zoomOut = (e: React.MouseEvent) => {
    e.stopPropagation();
    setScale((prev) => Math.max(prev - 0.25, 0.5));
  };
  const prevPage = (e: React.MouseEvent) => {
    e.stopPropagation();
    setPageNumber((prev) => Math.max(prev - 1, 1));
  };
  const nextPage = (e: React.MouseEvent) => {
    e.stopPropagation();
    setPageNumber((prev) => Math.min(prev + 1, numPages || 1));
  };
  const handlePrint = (e: React.MouseEvent) => {
    e.stopPropagation();
    window.open(url, '_blank', 'noopener,noreferrer');
  };
  const saveBlob = (blob: Blob) => {
    const blobUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = blobUrl;
    link.download = name || '';
    link.click();
    // Give the browser time to actually start the download from this blob
    // URL before it's revoked; some browsers process the click async.
    setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  };

  const handleDownload = async (e: React.MouseEvent<HTMLAnchorElement>) => {
    e.stopPropagation();
    // Browsers ignore `download` on cross-origin links (e.g. S3/Azure storage
    // URLs), which would navigate to the inline-served PDF instead of saving it.
    if (new URL(url, window.location.href).origin === window.location.origin) {
      return;
    }
    e.preventDefault();

    // Prefer the bytes PDF.js already loaded to render pages: no extra
    // request, and it still works when the storage URL allows navigation
    // (so the PDF renders) but denies the cross-origin fetch below (CORS).
    if (pdfRef.current) {
      try {
        const data = await pdfRef.current.getData();
        saveBlob(new Blob([data], { type: 'application/pdf' }));
        return;
      } catch {
        // fall through to fetching the URL directly
      }
    }

    try {
      const response = await fetch(url);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      saveBlob(await response.blob());
    } catch {
      // Best effort: open it in a new tab (this shows rather than saves
      // the PDF, since it's served inline, but at least isn't a dead
      // click). If that's blocked (e.g. a popup blocker), say so. No
      // 'noopener' feature: with it, window.open always returns null, so
      // a blocked popup couldn't be told apart; the opener is cut instead.
      const opened = window.open(url, '_blank');
      if (opened) {
        opened.opener = null;
      } else {
        toast.error('Failed to download PDF');
      }
    }
  };

  return (
    <div
      className={`flex flex-col bg-muted/20 border border-border rounded-md min-h-[50vh] ${
        className || ''
      }`}
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => setIsHovered(false)}
      onTouchStart={() => setIsHovered(true)}
    >
      {/* Sticky toolbar — lives in the normal flex flow so it never overlaps content */}
      <div
        className={`sticky top-0 z-10 shrink-0 flex flex-wrap items-center justify-between p-2 gap-2 bg-background/80 backdrop-blur-sm border-b border-border rounded-t-md transition-opacity duration-200 ${
          persistentToolbar || isHovered ? 'opacity-100' : 'opacity-0'
        }`}
      >
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            onClick={prevPage}
            disabled={pageNumber <= 1}
          >
            <ChevronLeft className="h-4 w-4" />
          </Button>
          <span className="text-xs text-muted-foreground w-16 text-center shadow-sm">
            {pageNumber} / {numPages || '?'}
          </span>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            onClick={nextPage}
            disabled={pageNumber >= (numPages || 1)}
          >
            <ChevronRight className="h-4 w-4" />
          </Button>
        </div>

        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            onClick={zoomOut}
            disabled={scale <= 0.5}
          >
            <ZoomOut className="h-4 w-4" />
          </Button>
          <span className="text-xs text-muted-foreground w-12 text-center shadow-sm">
            {Math.round(scale * 100)}%
          </span>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            onClick={zoomIn}
            disabled={scale >= 3}
          >
            <ZoomIn className="h-4 w-4" />
          </Button>
          <div className="w-px h-4 bg-border mx-1" />
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8 hidden md:flex"
            onClick={handlePrint}
            title="Print/Open PDF"
          >
            <Printer className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8"
            asChild
            title="Download PDF"
          >
            <a
              href={url}
              download
              rel="noopener noreferrer"
              onClick={handleDownload}
            >
              <Download className="h-4 w-4" />
            </a>
          </Button>
        </div>
      </div>

      <div className="flex-1 min-h-0 overflow-auto w-full bg-muted/10">
        <div className="w-fit min-w-full flex justify-center p-2 md:p-4">
          <Document
            file={url}
            onLoadSuccess={onDocumentLoadSuccess}
            loading={
              <div className="flex items-center justify-center p-8 text-muted-foreground">
                Loading PDF...
              </div>
            }
          >
            <Page
              pageNumber={pageNumber}
              scale={scale}
              renderTextLayer={true}
              renderAnnotationLayer={true}
              className="shadow-md bg-white max-w-full"
            />
          </Document>
        </div>
      </div>
    </div>
  );
}

interface Props {
  element: IPdfElement;
}

const PDFElement = ({ element }: Props) => {
  const [modalOpen, setModalOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const [previewWidth, setPreviewWidth] = useState(0);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const update = () => setPreviewWidth(el.clientWidth - 16);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const safeUrl = getSafeElementUrl(element.url);

  if (!safeUrl) {
    return (
      <span className={`${element.display}-pdf`}>
        <Attachment name={element.name} mime={element.mime} />
      </span>
    );
  }

  // A standalone page or sidebar display
  if (element.display === 'side' || element.display === 'page') {
    return (
      <PDFViewer
        url={safeUrl}
        name={element.name}
        startPage={element.page}
        className={`${element.display}-pdf w-full h-[80vh] flex-1`}
      />
    );
  }

  // Inline display
  return (
    <>
      <div
        ref={containerRef}
        role="button"
        tabIndex={0}
        aria-label="Open PDF in a larger view"
        className="inline-pdf relative group cursor-pointer border border-border rounded-md overflow-hidden bg-muted/20 w-full max-w-xs h-auto min-h-[160px] flex items-center justify-center hover:border-primary/50 transition-all p-2"
        onClick={() => setModalOpen(true)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            setModalOpen(true);
          }
        }}
      >
        <div className="absolute top-2 right-2 p-1.5 bg-background/80 backdrop-blur-sm rounded-md opacity-0 group-hover:opacity-100 transition-opacity z-10 shadow-sm">
          <Maximize2 className="h-4 w-4 text-foreground" />
        </div>

        <div className="flex flex-col items-center justify-center pointer-events-none">
          <Document
            file={safeUrl}
            loading={
              <div className="text-xs text-muted-foreground">
                Loading preview...
              </div>
            }
          >
            <Page
              pageNumber={element.page || 1}
              width={previewWidth > 0 ? previewWidth : undefined}
              renderTextLayer={false}
              renderAnnotationLayer={false}
              className="shadow-sm border border-border rounded-sm bg-white"
            />
          </Document>
          <div className="text-center mt-2">
            <span className="text-xs font-medium text-muted-foreground truncate w-full px-2 max-w-[200px] inline-block">
              {element.name || 'PDF Document'}
            </span>
          </div>
        </div>
      </div>

      <Dialog open={modalOpen} onOpenChange={setModalOpen}>
        <DialogPortal>
          <DialogOverlay className="bg-black/80 z-50" />
          <DialogContent className="border-none bg-transparent shadow-none max-w-none p-2 md:p-4 w-[100vw] h-[100vh] md:w-[95vw] md:h-[95vh] flex flex-col [&>button]:hidden z-[60]">
            <DialogTitle className="sr-only">View PDF</DialogTitle>
            <DialogDescription className="sr-only">
              A modal with a larger view of the PDF.
            </DialogDescription>
            <div className="flex justify-end mb-2">
              <DialogClose asChild>
                <Button
                  variant="ghost"
                  size="icon"
                  className="bg-background/80 backdrop-blur-sm hover:bg-background"
                  aria-label="Close"
                >
                  <X className="h-5 w-5" />
                </Button>
              </DialogClose>
            </div>
            <div className="flex-1 w-full bg-background rounded-lg overflow-hidden flex flex-col">
              <PDFViewer
                url={safeUrl}
                name={element.name}
                startPage={element.page}
                persistentToolbar
                className="w-full h-full"
              />
            </div>
          </DialogContent>
        </DialogPortal>
      </Dialog>
    </>
  );
};

export { PDFElement };
