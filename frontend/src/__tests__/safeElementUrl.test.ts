import { getSafeElementUrl } from '@/lib/safeElementUrl';
import { describe, expect, it } from 'vitest';

describe('getSafeElementUrl', () => {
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
});
