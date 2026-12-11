import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { type ChainlitAPI, ChainlitContext } from '@chainlit/react-client';

import { Markdown } from '@/components/Markdown';

vi.mock('@/components/i18n/Translator', () => ({
  default: () => null,
  useTranslation: () => ({ t: (key: string) => key, ready: true, i18n: {} })
}));

const apiClient = {
  buildEndpoint: (path: string) => `http://localhost:8000${path}`
} as unknown as ChainlitAPI;

function renderRaw(payload: string) {
  return render(
    <ChainlitContext.Provider value={apiClient}>
      <Markdown allowHtml>{payload}</Markdown>
    </ChainlitContext.Provider>
  );
}

describe('raw Markdown HTML style sanitizer', () => {
  it('removes style tags and imported stylesheets', () => {
    const { container } = renderRaw(
      '<style>@import url("https://attacker.invalid/stole.css");</style><p>safe</p>'
    );

    expect(container.querySelector('style')).toBeNull();
    expect(container.innerHTML).not.toContain('@import');
    expect(container.innerHTML).not.toContain('attacker.invalid');
    expect(container.textContent).toContain('safe');
  });

  it('removes global overlay CSS', () => {
    const { container } = renderRaw(
      '<style>body::after { content: ""; position: fixed; inset: 0; background: black; }</style><p>safe</p>'
    );

    expect(container.querySelector('style')).toBeNull();
    expect(container.innerHTML).not.toContain('body::after');
    expect(container.innerHTML).not.toContain('position: fixed');
    expect(container.innerHTML).not.toContain('inset: 0');
  });

  it('removes style tags nested inside SVG', () => {
    const { container } = renderRaw(
      '<svg><style>@import url("https://attacker.invalid/svg.css");</style><text>safe</text></svg>'
    );

    expect(container.querySelector('style')).toBeNull();
    expect(container.innerHTML).not.toContain('@import');
    expect(container.innerHTML).not.toContain('attacker.invalid');
    expect(container.querySelector('svg')?.textContent).toContain('safe');
  });

  it('preserves inline style attributes and safe formatting', () => {
    const { container } = renderRaw(
      '<p style="color: red">safe <strong>bold</strong> and <em>emphasis</em></p>'
    );

    expect(
      container.querySelector('[role="article"]')?.getAttribute('style')
    ).toBe('color: red;');
    expect(container.querySelector('.font-bold')?.textContent).toBe('bold');
    expect(container.querySelector('.italic')?.textContent).toBe('emphasis');
  });

  it.each([
    '<set attributeName="href" to="javascript:window.__auditXss=1"/>',
    '<animate attributeName="href" values="javascript:window.__auditXss=1"/>',
    '<animateMotion attributeName="href" to="javascript:window.__auditXss=1"/>',
    '<animateTransform attributeName="href" to="javascript:window.__auditXss=1"/>'
  ])('removes SVG mutation elements: %s', (mutation) => {
    const { container } = renderRaw(
      `<svg><a href="#safe" target="_blank">${mutation}<text>click</text></a></svg>`
    );

    expect(
      container.querySelector('set,animate,animateMotion,animateTransform')
    ).toBeNull();
    expect(container.querySelector('a')?.getAttribute('href')).toBe('#safe');
    expect(container.querySelector('svg')?.textContent).toContain('click');
  });

  it('removes javascript: URLs in SVG xlink:href', () => {
    const { container } = renderRaw(
      '<svg><a xlink:href="javascript:window.__auditXss=1"><text>click</text></a></svg>'
    );

    const anchor = container.querySelector('svg a');
    expect(anchor?.getAttribute('xlink:href')).toBeNull();
    expect(anchor?.getAttribute('href')).toBeNull();
    expect(container.querySelector('svg')?.textContent).toContain('click');
  });

  it('strips overlay positioning from style attributes', () => {
    const { container } = renderRaw(
      '<p style="position:fixed;inset:0;z-index:99999;background:#fff">safe</p>'
    );

    const style =
      container.querySelector('[role="article"]')?.getAttribute('style') ?? '';
    expect(style).not.toContain('fixed');
    expect(style).not.toContain('inset');
    expect(style).not.toContain('z-index');
    expect(style).toContain('background:');
  });

  it('strips url() references from style attributes but keeps inert styles', () => {
    const { container } = renderRaw(
      '<p style="background-image:url(https://attacker.invalid/x.png);color:red">safe</p>'
    );

    const style =
      container.querySelector('[role="article"]')?.getAttribute('style') ?? '';
    expect(style).not.toContain('attacker.invalid');
    expect(style).toContain('color: red');
  });

  // Built via char codes so this file needs no literal tag brackets in strings.
  const tag = (inner: string) =>
    `${String.fromCharCode(60)}${inner}${String.fromCharCode(62)}`;
  const anchor = (href: string, text: string) =>
    tag(`a href="${href}"`) + text + tag('/a');

  it('removes data: HTML and SVG hrefs, not only data:text/html', () => {
    const { container } = renderRaw(
      anchor(
        'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==',
        'html'
      ) + anchor('data:image/svg+xml,%3Csvg%3E', 'svg')
    );

    const anchors = container.querySelectorAll('a');
    expect(anchors.length).toBe(2);
    anchors.forEach((a) => {
      expect(a.getAttribute('href')).toBeNull();
    });
    expect(container.textContent).toContain('html');
    expect(container.textContent).toContain('svg');
  });

  it('keeps ordinary links', () => {
    const { container } = renderRaw(
      anchor('https://example.com/page', 'link') +
        anchor('mailto:user@example.com', 'mail') +
        anchor('/project/file/abc', 'relative')
    );

    const anchors = container.querySelectorAll('a');
    expect(anchors[0]?.getAttribute('href')).toBe('https://example.com/page');
    expect(anchors[1]?.getAttribute('href')).toBe('mailto:user@example.com');
    expect(anchors[2]?.getAttribute('href')).toBe('/project/file/abc');
  });

  it('removes non-allowlisted schemes', () => {
    const { container } = renderRaw(
      anchor('vbscript:msgbox(1)', 'v') + anchor('file:///etc/passwd', 'f')
    );

    container.querySelectorAll('a').forEach((a) => {
      expect(a.getAttribute('href')).toBeNull();
    });
  });

  it('removes images whose src is sanitized away instead of crashing', () => {
    const { container } = renderRaw(
      tag('img src="data:image/svg+xml,%3Csvg%3E"') +
        tag('img src="javascript:alert(1)"') +
        tag('img src="https://example.com/ok.png"')
    );

    const images = container.querySelectorAll('img');
    expect(images.length).toBe(1);
    expect(images[0]?.getAttribute('src')).toBe('https://example.com/ok.png');
  });

  it('renders markdown images with a rejected scheme without crashing', () => {
    const { container } = renderRaw(
      '![alt](data:text/html;base64,PHNjcmlwdD4='
    );

    expect(container.querySelector('img')).toBeNull();
  });
});
