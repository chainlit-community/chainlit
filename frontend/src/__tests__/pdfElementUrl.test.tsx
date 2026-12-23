import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { type IPdfElement } from '@chainlit/react-client';

import { PDFElement } from '@/components/Elements/PDF';

vi.mock('@/components/chat/MessageComposer/Attachment', () => ({
  Attachment: ({ name }: { name: string }) => <span>{name}</span>
}));

const element = (url: string): IPdfElement =>
  ({
    url,
    name: 'report.pdf',
    mime: 'application/pdf',
    display: 'inline'
  }) as unknown as IPdfElement;

describe('PDFElement URL handling', () => {
  it.each(['javascript:alert(1)', 'data:application/pdf;base64,JVBERi0xLjQ='])(
    'renders a plain attachment label without embedding for %s',
    (url) => {
      const { container } = render(<PDFElement element={element(url)} />);

      expect(container.querySelector('a')).toBeNull();
      expect(container.querySelector('embed')).toBeNull();
      expect(container.querySelector('object')).toBeNull();
      expect(container.textContent).toContain('report.pdf');
      expect(container.innerHTML).not.toContain(url);
    }
  );
});
