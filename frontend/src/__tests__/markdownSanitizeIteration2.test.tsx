import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { type ChainlitAPI, ChainlitContext } from '@chainlit/react-client';
import type * as ReactClientModule from '@chainlit/react-client';

import { Markdown } from '@/components/Markdown';

vi.mock('@chainlit/react-client', async () => {
  const actual = await vi.importActual<typeof ReactClientModule>(
    '@chainlit/react-client'
  );
  return {
    ...actual,
    useConfig: () => ({ config: { ui: {} } })
  };
});

vi.mock('@/components/i18n/Translator', () => ({
  default: () => null,
  useTranslation: () => ({ t: (key: string) => key, ready: true, i18n: {} })
}));

const apiClient = {
  buildEndpoint: (path: string) => `http://localhost:8000${path}`
} as unknown as ChainlitAPI;

function renderMarkdown(
  payload: string,
  props: { allowHtml?: boolean; latex?: boolean } = {}
) {
  return render(
    <ChainlitContext.Provider value={apiClient}>
      <Markdown allowHtml={props.allowHtml ?? true} latex={props.latex}>
        {payload}
      </Markdown>
    </ChainlitContext.Provider>
  );
}

const tag = (inner: string) =>
  `${String.fromCharCode(60)}${inner}${String.fromCharCode(62)}`;
const anchor = (href: string, text: string) =>
  tag(`a href="${href}"`) + text + tag('/a');

describe('raw Markdown HTML sanitizer (rehype-sanitize)', () => {
  it('removes script and style tags with their contents', () => {
    const { container } = renderMarkdown(
      '<style>@import url("https://attacker.invalid/x.css");</style><script>window.xss = 1</script><p>safe</p>'
    );

    expect(container.querySelector('style, script')).toBeNull();
    expect(container.innerHTML).not.toContain('@import');
    expect(container.innerHTML).not.toContain('attacker.invalid');
    expect(container.innerHTML).not.toContain('window.xss');
    expect(container.textContent).toContain('safe');
  });

  it.each([
    '<iframe src="https://example.com/embed">frame text</iframe>',
    '<form action="/x"><button>Submit</button><input name="x" /></form>',
    '<object data="https://example.com/x">object text</object>',
    '<embed src="https://example.com/x" />',
    '<svg><text>svg text</text></svg>'
  ])('removes active container and its contents: %s', (payload) => {
    const { container } = renderMarkdown(`${payload}<p>safe</p>`);

    expect(container.textContent).toContain('safe');
    expect(container.textContent).not.toContain('frame text');
    expect(container.textContent).not.toContain('Submit');
    expect(container.textContent).not.toContain('object text');
    expect(container.textContent).not.toContain('svg text');
    expect(
      container.querySelector('iframe, form, button, object, embed, svg, style')
    ).toBeNull();
  });

  it('preserves safe inline styles and formatting', () => {
    const { container } = renderMarkdown(
      '<p style="color: red; background-color: yellow; text-align: center; font-weight: bold; font-family: Arial">safe <strong>bold</strong> and <em>emphasis</em> —</p>'
    );

    const article = container.querySelector<HTMLElement>('[role="article"]');
    expect(article?.style.color).toBe('red');
    expect(article?.style.backgroundColor).toBe('yellow');
    expect(article?.style.textAlign).toBe('center');
    expect(article?.style.fontWeight).toBe('bold');
    expect(container.querySelector('.font-bold')?.textContent).toBe('bold');
    expect(container.querySelector('.italic')?.textContent).toBe('emphasis');
  });

  it.each([
    'position:fixed;inset:0;z-index:99999;background:#fff',
    'posi/**/tion:fixed',
    'background-image:url(https://attacker.invalid/x.png);color:red',
    'color:expression(alert(1))'
  ])('removes unsafe inline style attribute: %s', (style) => {
    const { container } = renderMarkdown(`<p style="${style}">safe</p>`);

    const article = container.querySelector<HTMLElement>('[role="article"]');
    const styleValue = article?.getAttribute('style') ?? '';
    expect(styleValue).not.toContain('fixed');
    expect(styleValue).not.toContain('inset');
    expect(styleValue).not.toContain('z-index');
    expect(styleValue).not.toContain('attacker.invalid');
    expect(styleValue).not.toContain('expression');
  });

  it.each([
    'javascript:alert(1)',
    'java\tscript:alert(1)',
    'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==',
    'vbscript:msgbox(1)',
    'file:///etc/passwd'
  ])('strips unsafe link scheme %s', (url) => {
    const { container } = renderMarkdown(anchor(url, 'click'));

    const link = container.querySelector('a');
    expect(link?.getAttribute('href')).toBeNull();
    expect(container.textContent).toContain('click');
  });

  it('keeps ordinary links and adds rel=noopener noreferrer', () => {
    const { container } = renderMarkdown(
      anchor('https://example.com/page', 'link') +
        anchor('mailto:user@example.com', 'mail') +
        anchor('/project/file/abc', 'relative')
    );

    const anchors = container.querySelectorAll('a');
    expect(anchors[0]?.getAttribute('href')).toBe('https://example.com/page');
    expect(anchors[1]?.getAttribute('href')).toBe('mailto:user@example.com');
    expect(anchors[2]?.getAttribute('href')).toBe('/project/file/abc');
    anchors.forEach((link) => {
      expect(link.getAttribute('target')).toBe('_blank');
      expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    });
  });

  it('preserves GFM task-list checkboxes with HTML enabled', () => {
    const { container } = renderMarkdown('- [x] done\n- [ ] pending');

    const inputs = container.querySelectorAll<HTMLInputElement>(
      'input[type="checkbox"]'
    );
    expect(inputs.length).toBe(2);
    expect(inputs[0].checked).toBe(true);
    expect(inputs[0].disabled).toBe(true);
    expect(inputs[1].checked).toBe(false);
    expect(inputs[1].disabled).toBe(true);
  });

  it('runs rehype-katex after sanitization so LaTeX markup survives', () => {
    const { container } = renderMarkdown(
      'Inline $x^2$ math\n\n$$\n\\frac{1}{2}\n$$',
      { latex: true }
    );

    expect(container.querySelectorAll('.katex').length).toBeGreaterThan(0);
    expect(container.querySelector('.katex-display')).not.toBeNull();
  });

  it.each(['::: warning\nAlert body\n:::', ':::warning\nAlert body\n:::'])(
    'keeps ::: alert syntax rendering: %s',
    (payload) => {
      const { container } = renderMarkdown(payload);

      expect(container.textContent).toContain('Alert body');
      expect(container.textContent).toContain('alerts.warning');
    }
  );

  it('keeps GFM footnotes with matching id and href targets', () => {
    const { container } = renderMarkdown(
      'Footnote reference[^1].\n\n[^1]: Footnote body'
    );

    expect(container.querySelector('section[data-footnotes]')).not.toBeNull();
    expect(container.textContent).toContain('Footnote body');
    const backref = container.querySelector<HTMLAnchorElement>(
      'a[data-footnote-backref]'
    );
    expect(backref).not.toBeNull();
    const href = backref?.getAttribute('href') ?? '';
    expect(href.startsWith('#')).toBe(true);
    expect(container.querySelector(`[id="${href.slice(1)}"]`)).not.toBeNull();
  });

  it('keeps the streaming cursor marker with HTML enabled', () => {
    const { container } = renderMarkdown('hello\u200B');

    expect(container.querySelector('.loading-cursor')).not.toBeNull();
  });

  it('allows raw video tags and their attributes', () => {
    const { container } = renderMarkdown(
      '<video src="https://example.com/v.mp4" poster="https://example.com/p.jpg" controls></video>'
    );

    const video = container.querySelector('video');
    expect(video?.getAttribute('src')).toBe('https://example.com/v.mp4');
    expect(video?.getAttribute('poster')).toBe('https://example.com/p.jpg');
  });

  it('removes unsafe video sources', () => {
    const { container } = renderMarkdown(
      '<video src="javascript:alert(1)"></video>'
    );

    expect(container.querySelector('video')?.getAttribute('src')).toBeNull();
  });

  it('removes images whose src is sanitized away instead of crashing', () => {
    const { container } = renderMarkdown(
      tag('img src="data:image/svg+xml,%3Csvg%3E"') +
        tag('img src="javascript:alert(1)"') +
        tag('img src="https://example.com/ok.png"')
    );

    const images = container.querySelectorAll('img');
    expect(images.length).toBe(1);
    expect(images[0]?.getAttribute('src')).toBe('https://example.com/ok.png');
  });

  it('renders markdown images with a rejected scheme without crashing', () => {
    const { container } = renderMarkdown(
      '![alt](data:text/html;base64,PHNjcmlwdD4=)'
    );

    expect(container.querySelector('img')).toBeNull();
  });
});
