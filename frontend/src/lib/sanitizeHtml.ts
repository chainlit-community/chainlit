import type { Element, Root } from 'hast';
import { visit } from 'unist-util-visit';

/**
 * Active-content allowlist for raw Markdown HTML.
 *
 * `unsafe_allow_html` opts into HTML formatting, not into executable
 * documents. Active containers are removed rather than merely cleaned of
 * attributes. Raw style elements can import remote CSS or apply global rules
 * to the embedding document, so they are blocked; style attributes are
 * filtered down to inert declarations (no positioning overlays, no url()).
 */
const BLOCKED_TAGS: Record<string, true> = {
  animate: true,
  animatemotion: true,
  animatetransform: true,
  base: true,
  button: true,
  embed: true,
  form: true,
  iframe: true,
  input: true,
  link: true,
  meta: true,
  object: true,
  option: true,
  script: true,
  select: true,
  set: true,
  style: true,
  textarea: true
};

const URL_ATTRIBUTES: Record<string, true> = {
  action: true,
  data: true,
  formaction: true,
  href: true,
  poster: true,
  src: true,
  // hast normalizes `xlink:href` to the property name `xLinkHref`, which
  // lowercases to `xlinkhref` — match that, not the serialized attribute.
  xlinkhref: true
};

const ALLOWED_URL_SCHEMES = {
  blob: true,
  http: true,
  https: true,
  mailto: true,
  tel: true
} as const;

function isExecutableUrl(value: unknown): boolean {
  if (typeof value !== 'string') return false;
  const normalized = value
    .trim()
    .toLowerCase()
    .replace(/[\p{Cc}\s]+/gu, '');

  const schemeMatch = /^([a-z][a-z0-9+.-]*):/.exec(normalized);
  if (!schemeMatch) return false;
  const scheme = schemeMatch[1];
  // All data: URLs are blocked: non-image types can smuggle active markup,
  // and react-markdown's default URL transform strips data: downstream anyway.
  return !Object.hasOwn(ALLOWED_URL_SCHEMES, scheme);
}

const BLOCKED_STYLE_PROPERTIES: Record<string, true> = {
  behavior: true,
  inset: true,
  'inset-block': true,
  'inset-block-end': true,
  'inset-block-start': true,
  'inset-inline': true,
  'inset-inline-end': true,
  'inset-inline-start': true,
  '-moz-binding': true,
  'z-index': true
};

const BLOCKED_STYLE_VALUE = /url\s*\(|expression\s*\(|javascript:|vbscript:/i;

function sanitizeStyleValue(value: unknown): string | null {
  if (typeof value !== 'string') return null;

  const kept: string[] = [];
  for (const declaration of value.split(';')) {
    const colon = declaration.indexOf(':');
    if (colon <= 0) continue;
    const property = declaration.slice(0, colon).trim().toLowerCase();
    const propertyValue = declaration.slice(colon + 1).trim();
    if (!property || !propertyValue) continue;

    // Strip CSS comments and backslash escapes so `url/**/(...)` or
    // `u\rl(...)` cannot smuggle a blocked value past the check.
    const normalizedValue = propertyValue
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/\\(.)/g, '$1')
      .toLowerCase();
    if (BLOCKED_STYLE_VALUE.test(normalizedValue)) continue;
    if (Object.hasOwn(BLOCKED_STYLE_PROPERTIES, property)) continue;
    if (
      property === 'position' &&
      (normalizedValue === 'fixed' || normalizedValue === 'absolute')
    ) {
      continue;
    }
    kept.push(`${property}: ${propertyValue}`);
  }

  return kept.length ? `${kept.join('; ')};` : null;
}

export function sanitizeRawHtml() {
  return (tree: Root) => {
    visit(tree, 'element', (node: Element, index, parent) => {
      if (!parent || index === undefined) return;

      if (Object.hasOwn(BLOCKED_TAGS, node.tagName.toLowerCase())) {
        parent.children.splice(index, 1);
        return index;
      }

      const properties = node.properties;
      if (!properties) return;

      for (const key of Object.keys(properties)) {
        const normalizedKey = key.toLowerCase();
        if (normalizedKey.startsWith('on') || normalizedKey === 'srcdoc') {
          delete properties[key];
          continue;
        }
        if (normalizedKey === 'style') {
          const cleaned = sanitizeStyleValue(properties[key]);
          if (cleaned === null) {
            delete properties[key];
          } else {
            properties[key] = cleaned;
          }
          continue;
        }
        if (
          Object.hasOwn(URL_ATTRIBUTES, normalizedKey) &&
          isExecutableUrl(properties[key])
        ) {
          delete properties[key];
        }
      }

      // An image whose src was deleted above (or never had one) is unusable:
      // remove the node instead of leaving an img without a source for
      // renderers to dereference.
      if (node.tagName === 'img') {
        const src = properties.src;
        if (typeof src !== 'string' || !src) {
          parent.children.splice(index, 1);
          return index;
        }
      }

      if (node.tagName === 'a' && properties.target === '_blank') {
        properties.rel = ['noopener', 'noreferrer'];
      }
    });
  };
}
