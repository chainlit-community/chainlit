import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { type IFileElement } from '@chainlit/react-client';

import { FileElement } from '@/components/Elements/File';

vi.mock('@/components/chat/MessageComposer/Attachment', () => ({
  Attachment: ({ name }: { name: string }) => <span>{name}</span>
}));

const element = (url: string): IFileElement =>
  ({
    url,
    name: 'report.pdf',
    mime: 'application/pdf',
    display: 'inline'
  }) as unknown as IFileElement;

describe('FileElement URL handling', () => {
  it('links to https element URLs', () => {
    const { container } = render(
      <FileElement element={element('https://cdn.example/report.pdf')} />
    );

    expect(container.querySelector('a')?.getAttribute('href')).toBe(
      'https://cdn.example/report.pdf'
    );
  });

  it('links to same-origin relative element URLs', () => {
    const { container } = render(
      <FileElement element={element('/project/file/abc')} />
    );

    expect(container.querySelector('a')?.getAttribute('href')).toBe(
      '/project/file/abc'
    );
  });

  it('renders no link for javascript: element URLs', () => {
    const { container } = render(
      <FileElement element={element('javascript:alert(1)')} />
    );

    expect(container.querySelector('a')).toBeNull();
    expect(container.textContent).toContain('report.pdf');
  });
});
