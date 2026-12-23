/**
 * A server-emitted element URL is only navigable if it resolves to http(s)
 * (or a same-tab blob). `javascript:`, `data:`, `vbscript:` and friends are
 * refused so a hostile element degrades to a non-link instead of executing
 * script in the app origin when clicked. Relative URLs resolve against the
 * document base URI and are allowed.
 */
export const getSafeElementUrl = (url?: string | null): string | null => {
  if (typeof url !== 'string' || !url) return null;

  let parsed: URL;
  try {
    parsed = new URL(url, document.baseURI);
  } catch {
    return null;
  }

  if (
    parsed.protocol !== 'http:' &&
    parsed.protocol !== 'https:' &&
    parsed.protocol !== 'blob:'
  ) {
    return null;
  }

  return url;
};
