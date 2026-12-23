import { getSafeElementUrl } from '@/lib/safeElementUrl';
import { afterEach, describe, expect, it, vi } from 'vitest';

describe('getSafeElementUrl', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    'https://cdn.example/file.pdf',
    'http://cdn.example/file.pdf',
    '/project/file/abc-123',
    'project/file/relative',
    'blob:http://localhost:3000/550e8400-e29b-41d4-a716-446655440000'
  ])('allows %s', (url) => {
    expect(getSafeElementUrl(url)).toBe(url);
  });

  it.each([
    'javascript:alert(1)',
    'JaVaScRiPt:alert(1)',
    'java\tscript:alert(1)',
    'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==',
    'vbscript:msgbox(1)',
    ''
  ])('refuses %s', (url) => {
    expect(getSafeElementUrl(url)).toBeNull();
  });

  it('refuses missing urls', () => {
    expect(getSafeElementUrl(undefined)).toBeNull();
    expect(getSafeElementUrl(null)).toBeNull();
  });

  it('refuses non-string values such as react-pdf objects', () => {
    expect(
      getSafeElementUrl({
        url: 'data:application/pdf;base64,JVBERi0xLjQ='
      } as unknown as string)
    ).toBeNull();
    expect(getSafeElementUrl(42 as unknown as string)).toBeNull();
  });

  it('uses document.baseURI rather than window.location.origin', () => {
    // In an about:blank iframe window.location.origin is the string "null";
    // absolute URLs must still resolve and remain usable.
    vi.stubGlobal('window', {
      location: { origin: 'null' }
    });

    expect(getSafeElementUrl('https://cdn.example/file.pdf')).toBe(
      'https://cdn.example/file.pdf'
    );
  });
});
