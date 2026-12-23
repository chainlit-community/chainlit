import { defaultSchema } from 'rehype-sanitize';
import type { Options } from 'rehype-sanitize';

type AttributeList = NonNullable<NonNullable<Options['attributes']>[string]>;
type AttributeDefinition = AttributeList[number];

/**
 * Inline styles are only kept when every declaration uses one of these
 * harmless presentational properties and no url()/expression()/quotes tricks.
 * Anything else drops the whole style attribute (rehype-sanitize treats a
 * schema property definition as an allow-list for the entire value).
 */
const SAFE_INLINE_STYLE =
  /^\s*(?:color|background-color|text-align|font(?:-style|-weight|-size|-family|-variant)?)\s*:\s*[^;{}()<>]+(?:\s*;\s*(?:color|background-color|text-align|font(?:-style|-weight|-size|-family|-variant)?)\s*:\s*[^;{}()<>]+)*\s*;?\s*$/i;

const defaultAttributes = defaultSchema.attributes ?? {};
const defaultTagNames = defaultSchema.tagNames ?? [];
const defaultStrip = defaultSchema.strip ?? [];

const safeStyleAttribute: AttributeDefinition = ['style', SAFE_INLINE_STYLE];
const codeClassAttribute: AttributeDefinition = [
  'className',
  /^language-./,
  'math-inline',
  'math-display'
];

const codeAttributes = (defaultAttributes.code ?? []).filter(
  (attribute) => !(Array.isArray(attribute) && attribute[0] === 'className')
);

/**
 * Sanitizer schema for raw HTML rendered by `Markdown` when `unsafe_allow_html`
 * is enabled. Built on rehype-sanitize's default (GitHub-like) schema with
 * only what Chainlit's Markdown pipeline needs added back:
 *
 * - GFM task-list checkboxes and footnotes (default schema, clobberPrefix ''
 *   so footnote id/href pairs still match)
 * - remark-math's math-inline/math-display classes on code (rehype-katex runs
 *   after sanitization)
 * - Alerts and the streaming cursor custom elements, plus raw video
 * - a short presentational inline-style allowlist
 *
 * Active content that isn't explicitly allowed is dropped with its children:
 * style/script, iframes, forms, buttons, object/embed and inline SVG.
 */
export const markdownSanitizeSchema: Options = {
  ...defaultSchema,
  clobberPrefix: '',
  attributes: {
    ...defaultAttributes,
    '*': [...(defaultAttributes['*'] ?? []), safeStyleAttribute],
    code: [...codeAttributes, codeClassAttribute],
    Alert: ['variant'],
    alert: ['variant'],
    blinkingCursor: ['text'],
    blinkingcursor: ['text'],
    video: [
      'src',
      'poster',
      'controls',
      'width',
      'height',
      'preload',
      'loop',
      'muted',
      'autoPlay',
      'playsInline'
    ]
  },
  protocols: {
    ...defaultSchema.protocols,
    poster: ['http', 'https']
  },
  tagNames: [
    ...defaultTagNames,
    'Alert',
    'alert',
    'blinkingCursor',
    'blinkingcursor',
    'video'
  ],
  strip: [
    ...defaultStrip,
    'style',
    'iframe',
    'form',
    'button',
    'object',
    'embed',
    'textarea',
    'select',
    'option',
    'svg'
  ]
};
