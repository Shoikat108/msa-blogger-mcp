"use strict";

const STORAGE_KEYS = {
  CONFIG: "msa_blogger_config",
  TOKEN: "msa_blogger_token",
  MEMORY: "msa_blogger_memory",
  MEMORY_BAK: "msa_blogger_memory_bak",
  FB_SHARED: "msa_blogger_fb_shared",
};

const VERSION = "1.4.0";
const API_BASE = "https://www.googleapis.com/blogger/v3";
const ALLOWED_GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token";
const RETRYABLE_CODES = new Set([429, 500, 502, 503, 504]);
const SAFE_RETRY_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;

function validateGoogleTokenUri(rawUri) {
  const clean = String(rawUri || ALLOWED_GOOGLE_TOKEN_URI).trim();
  let parsed;
  try {
    parsed = new URL(clean);
  } catch (_) {
    throw new Error(`Rejected invalid OAuth token_uri: ${clean}`);
  }
  const normalized = `${parsed.protocol}//${parsed.hostname.toLowerCase()}${parsed.pathname}`;
  if (parsed.protocol !== "https:" || parsed.search || parsed.hash || parsed.username || parsed.password || normalized !== ALLOWED_GOOGLE_TOKEN_URI) {
    throw new Error(`Rejected untrusted OAuth token_uri: ${clean}. Only ${ALLOWED_GOOGLE_TOKEN_URI} is allowed.`);
  }
  return normalized;
}

function detectImageFormat(bytes) {
  if (!bytes || bytes.length < 6) return null;
  if (bytes.length >= 8 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47) return "png";
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return "jpeg";
  if (bytes.length >= 12 && asciiAt(bytes, 0, 4) === "RIFF" && asciiAt(bytes, 8, 4) === "WEBP") return "webp";
  const h6 = asciiAt(bytes, 0, 6);
  if (h6 === "GIF87a" || h6 === "GIF89a") return "gif";
  const head = bytesToUtf8(bytes.subarray(0, 512)).trimStart();
  if (head.startsWith("<svg") || head.startsWith("<?xml") || head.startsWith("<!--")) {
    const full = bytesToUtf8(bytes);
    if (/<!\s*(?:DOCTYPE|ENTITY)\b/i.test(full)) return null;
    if (/<svg\b/i.test(full)) return "svg";
  }
  return null;
}

const ALLOWED_HTML_TAGS = new Set([
  "a", "abbr", "article", "aside", "b", "blockquote", "br", "caption", "cite",
  "code", "col", "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt",
  "em", "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
  "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "nav", "ol",
  "p", "pre", "q", "s", "samp", "section", "small", "span", "strong", "style",
  "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead",
  "time", "tr", "u", "ul", "var", "wbr",
  "svg", "g", "defs", "lineargradient", "radialgradient", "stop", "rect",
  "circle", "ellipse", "line", "polyline", "polygon", "path", "text", "tspan",
  "title", "desc", "clippath", "mask", "pattern", "marker", "symbol", "use",
]);
const ALLOWED_ATTRS = new Set([
  "id", "class", "title", "lang", "dir", "style", "role",
  "aria-label", "aria-labelledby", "aria-describedby", "aria-hidden", "tabindex",
  "href", "target", "rel", "src", "alt", "width", "height", "loading", "decoding",
  "srcset", "sizes", "colspan", "rowspan", "scope", "headers", "span", "align",
  "valign", "start", "type", "reversed", "open", "datetime", "cite",
  "xmlns", "viewbox", "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
  "dx", "dy", "d", "points", "fill", "fill-opacity", "fill-rule", "stroke",
  "stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-dasharray",
  "stroke-dashoffset", "stroke-opacity", "opacity", "transform", "font-family",
  "font-size", "font-weight", "font-style", "text-anchor", "dominant-baseline",
  "letter-spacing", "offset", "stop-color", "stop-opacity", "gradientunits",
  "gradienttransform", "clip-path", "mask", "marker-start", "marker-mid",
  "marker-end", "preserveaspectratio",
]);
const SAFE_RASTER_DATA_RE = /^data:image\/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=\s]+$/i;
const UNSAFE_CSS_RE = /(?:expression\s*\(|javascript\s*:|vbscript\s*:|@import\b|behavior\s*:|-moz-binding\s*:|url\s*\(\s*['"]?\s*(?:javascript|vbscript|data\s*:\s*(?:text\/html|image\/svg)))/i;

function isSafeAttrUrl(rawVal, isImgSrc, isSvgFragmentOnly) {
  const decoded = decodeHtmlEntities(String(rawVal || "")).trim();
  const compact = decoded.replace(/[\s\x00-\x1f]+/g, "").toLowerCase();
  if (!compact) return false;
  if (isSvgFragmentOnly) return compact.startsWith("#") && compact.length > 1;
  if (isImgSrc && SAFE_RASTER_DATA_RE.test(decoded)) return true;
  if (compact.startsWith("//")) return false;
  return compact.startsWith("https://") || compact.startsWith("http://") || compact.startsWith("mailto:") || compact.startsWith("#") || compact.startsWith("/");
}

function sanitizeBloggerHtml(rawHtml) {
  let s = String(rawHtml || "");
  // Drop dangerous active subtrees completely
  s = s.replace(/<(script|iframe|object|embed|applet|form|input|button|textarea|select|option|meta|base|link|frame|frameset|noscript|template|foreignobject|animate|animatetransform|animatemotion|set|handler|listener|metadata)\b[^>]*>[\s\S]*?<\/\1>/gi, "");
  s = s.replace(/<(script|iframe|object|embed|applet|form|input|button|textarea|select|option|meta|base|link|frame|frameset|noscript|template|foreignobject|animate|animatetransform|animatemotion|set|handler|listener|metadata)\b[^>]*\/?>/gi, "");
  // Sanitize <style> block contents
  s = s.replace(/<style\b([^>]*)>([\s\S]*?)<\/style>/gi, (_, _attrs, css) => {
    const cleanCss = String(css || "")
      .replace(/@import\b[^;]*;?/gi, "")
      .replace(/expression\s*\([^)]*\)/gi, "")
      .replace(/(?:javascript|vbscript)\s*:/gi, "")
      .replace(/(?:behavior|-moz-binding)\s*:[^;{}]*;?/gi, "");
    return `<style>${cleanCss}</style>`;
  });
  // Allowlist filter every remaining tag and its attributes
  s = s.replace(/<\/?([a-zA-Z][a-zA-Z0-9:-]*)([^>]*)>/g, (full, rawTag, rawAttrs) => {
    const tag = rawTag.toLowerCase();
    if (!ALLOWED_HTML_TAGS.has(tag)) return "";
    if (full.startsWith("</")) return `</${tag}>`;
    const isSelfClose = /\/\s*>$/.test(full);
    const isSvgTag = tag === "svg" || tag === "use" || tag === "path" || tag === "g" || tag === "rect" || tag === "circle" || tag === "line" || tag === "text";
    const kept = [];
    const attrRe = /([a-zA-Z_:][a-zA-Z0-9_.:-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
    let m;
    while ((m = attrRe.exec(rawAttrs || "")) !== null) {
      const k = m[1].toLowerCase();
      const v = m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] || ""));
      if (k.startsWith("on") || !ALLOWED_ATTRS.has(k)) continue;
      if (k === "href") {
        if (!isSafeAttrUrl(v, false, isSvgTag)) continue;
      } else if (k === "src") {
        if (!isSafeAttrUrl(v, tag === "img", false)) continue;
      } else if (k === "style") {
        if (UNSAFE_CSS_RE.test(v)) continue;
      } else if (k === "target" && v.toLowerCase() !== "_blank" && v.toLowerCase() !== "_self") {
        continue;
      }
      const escV = v.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      kept.push(` ${k}="${escV}"`);
    }
    return `<${tag}${kept.join("")}${isSelfClose ? " />" : ">"}`;
  });
  return s.trim();
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function nowStamp(compact = false) {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const date = `${d.getFullYear()}${compact ? "" : "-"}${pad(d.getMonth() + 1)}${compact ? "" : "-"}${pad(d.getDate())}`;
  const time = `${pad(d.getHours())}${compact ? "" : ":"}${pad(d.getMinutes())}${compact ? "" : ":"}${pad(d.getSeconds())}`;
  return compact ? `${date}_${time}` : `${date} ${time}`;
}

function bytesToBase64(bytes) {
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

function base64ToBytes(b64) {
  const bin = atob(b64.replace(/\s+/g, ""));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function utf8ToBytes(str) {
  return new TextEncoder().encode(str);
}

function bytesToUtf8(bytes) {
  return new TextDecoder("utf-8", { fatal: false }).decode(bytes);
}

function concatChunks(chunks) {
  let total = 0;
  for (const c of chunks) total += c.length;
  const out = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) {
    out.set(c, off);
    off += c.length;
  }
  return out;
}

function asciiAt(bytes, offset, len) {
  let s = "";
  for (let i = 0; i < len; i++) s += String.fromCharCode(bytes[offset + i]);
  return s;
}

function stripImageMetadata(data) {
  const n = data.length;
  if (n >= 8 && data[0] === 0x89 && data[1] === 0x50 && data[2] === 0x4e && data[3] === 0x47) {
    const keep = new Set(["IHDR", "PLTE", "IDAT", "IEND", "tRNS", "gAMA", "cHRM", "sRGB", "iCCP", "bKGD", "pHYs", "acTL", "fcTL", "fdAT"]);
    const dv = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const chunks = [data.subarray(0, 8)];
    let pos = 8;
    while (pos + 8 <= n) {
      const length = dv.getUint32(pos, false);
      const ctype = asciiAt(data, pos + 4, 4);
      const chunkEnd = pos + 12 + length;
      if (chunkEnd > n) return data;
      if (keep.has(ctype)) chunks.push(data.subarray(pos, chunkEnd));
      pos = chunkEnd;
      if (ctype === "IEND") break;
    }
    return concatChunks(chunks);
  }

  if (n >= 2 && data[0] === 0xff && data[1] === 0xd8) {
    const dv = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const chunks = [new Uint8Array([0xff, 0xd8])];
    let pos = 2;
    while (pos < n) {
      if (data[pos] !== 0xff) return data;
      while (pos < n && data[pos] === 0xff) pos++;
      if (pos >= n) break;
      const marker = data[pos++];
      if (marker === 0xd9) { chunks.push(new Uint8Array([0xff, 0xd9])); break; }
      if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd8)) { chunks.push(new Uint8Array([0xff, marker])); continue; }
      if (marker === 0xda) { chunks.push(new Uint8Array([0xff, 0xda])); chunks.push(data.subarray(pos)); break; }
      if (pos + 2 > n) return data;
      const segLen = dv.getUint16(pos, false);
      const segEnd = pos + segLen;
      if (segLen < 2 || segEnd > n) return data;
      let strip = false;
      if (marker === 0xfe) strip = true;
      else if (marker === 0xe2) {
        const prefix = segEnd - (pos + 2) >= 12 ? asciiAt(data, pos + 2, 12) : "";
        if (prefix !== "ICC_PROFILE\x00") strip = true;
      } else if (marker >= 0xe1 && marker <= 0xef && marker !== 0xee) strip = true;
      if (!strip) { chunks.push(new Uint8Array([0xff, marker])); chunks.push(data.subarray(pos, segEnd)); }
      pos = segEnd;
    }
    return concatChunks(chunks);
  }

  if (n >= 12 && asciiAt(data, 0, 4) === "RIFF" && asciiAt(data, 8, 4) === "WEBP") {
    const dv = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const stripChunks = new Set(["EXIF", "XMP ", "C2PA", "JUMB"]);
    const bodyParts = [];
    let pos = 12;
    while (pos + 8 <= n) {
      const fourcc = asciiAt(data, pos, 4);
      const csize = dv.getUint32(pos + 4, true);
      const padded = csize + (csize & 1);
      const chunkEnd = pos + 8 + padded;
      if (chunkEnd > n) return data;
      if (!stripChunks.has(fourcc)) {
        if (fourcc === "VP8X" && csize >= 10) {
          const copy = new Uint8Array(data.subarray(pos, chunkEnd));
          copy[8] &= ~0x0c;
          bodyParts.push(copy);
        } else bodyParts.push(data.subarray(pos, chunkEnd));
      }
      pos = chunkEnd;
    }
    const body = concatChunks(bodyParts);
    const header = new Uint8Array(12);
    header.set(utf8ToBytes("RIFF"), 0);
    new DataView(header.buffer).setUint32(4, 4 + body.length, true);
    header.set(utf8ToBytes("WEBP"), 8);
    return concatChunks([header, body]);
  }
  return data;
}

function cleanSvgCode(svgText) {
  let out = String(svgText || "").trim();
  if (/<!\s*(?:DOCTYPE|ENTITY)\b/i.test(out)) {
    throw new Error("SVG containing DOCTYPE or ENTITY declarations is not allowed.");
  }
  out = out.replace(/<!--[\s\S]*?-->/g, "");
  out = sanitizeBloggerHtml(out);
  if (!/<svg\b/i.test(out)) {
    throw new Error("Valid <svg>...</svg> markup is required.");
  }
  if (!/xmlns\s*=\s*["']http:\/\/www\.w3\.org\/2000\/svg["']/i.test(out)) {
    out = out.replace(/<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
  }
  return out.trim();
}

function decodeHtmlEntities(str) {
  return String(str || "")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'");
}

function extractPostMediaAndSummary(htmlContent, maxChars = 600) {
  const htmlStr = String(htmlContent || "");
  const imgs = [];
  const imgRe = /<img[^>]+src=["']([^"']+)["']/gi;
  let m;
  while ((m = imgRe.exec(htmlStr)) !== null) imgs.push(m[1]);
  let featuredImg = "";
  let isSvg = false;
  for (const u of imgs) {
    if (/\.(jpg|jpeg|png|webp)$/.test(u.split("?")[0].toLowerCase())) {
      featuredImg = u;
      break;
    }
  }
  if (!featuredImg && imgs.length > 0) {
    featuredImg = imgs[0];
    isSvg = featuredImg.split("?")[0].toLowerCase().endsWith(".svg");
  }
  let clean = htmlStr.replace(/<(style|script)\b[^>]*>[\s\S]*?<\/\1>/gi, " ").replace(/<[^>]+>/g, " ");
  clean = decodeHtmlEntities(clean).replace(/\s+/g, " ").trim();
  return { featuredImg, isSvg, excerpt: clean.slice(0, maxChars) };
}

function compactPost(p, includeBody = false, verbose = false, blogId = "") {
  const pid = String(p.id || "");
  const bid = String((p.blog && p.blog.id) || blogId || "");
  const content = String(p.content || "");
  const { featuredImg, excerpt } = extractPostMediaAndSummary(content, 280);
  const item = {
    id: pid,
    status: p.status || "LIVE",
    title: p.title || "",
    url: p.url || "",
    published: p.published || "",
    updated: p.updated || "",
    labels: p.labels || [],
  };
  if (bid && pid) item.edit_url = `https://www.blogger.com/blog/post/edit/${bid}/${pid}`;
  if (featuredImg) item.featured_image = featuredImg;
  if (includeBody) item.html_content = content;
  else if (excerpt) item.excerpt = excerpt;
  if (verbose) {
    item.author = (p.author && p.author.displayName) || "";
    item.comments_count = Number((p.replies && p.replies.totalItems) || 0);
    item.reader_comments = p.readerComments || "";
    if (p.customMetaData !== undefined) item.custom_meta_data = p.customMetaData;
  }
  return item;
}

function compactPage(pg, includeBody = false, blogId = "") {
  const pgId = String(pg.id || "");
  const bid = String((pg.blog && pg.blog.id) || blogId || "");
  const content = String(pg.content || "");
  const { excerpt } = extractPostMediaAndSummary(content, 240);
  const item = {
    id: pgId,
    status: pg.status || "LIVE",
    title: pg.title || "",
    url: pg.url || "",
    published: pg.published || "",
    updated: pg.updated || "",
  };
  if (bid && pgId) item.edit_url = `https://www.blogger.com/blog/page/edit/${bid}/${pgId}`;
  if (includeBody) item.html_content = content;
  else if (excerpt) item.excerpt = excerpt;
  return item;
}

function normalizeBlogUrl(rawUrl) {
  let u = String(rawUrl || "").trim();
  if (!/^https?:\/\//i.test(u)) u = "https://" + u;
  const parsed = new URL(u);
  const host = parsed.hostname.toLowerCase();
  const path = decodeURIComponent(parsed.pathname || "/").replace(/\/+$/, "") || "/";
  return { cleanUrl: `https://${host}${path}`, host, path };
}

function parseDotEnv(text) {
  const out = {};
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const idx = line.indexOf("=");
    out[line.slice(0, idx).trim()] = line.slice(idx + 1).trim().replace(/^["']|["']$/g, "");
  }
  return out;
}

function formatGoogleError(status, rawText, context = "") {
  const low = String(rawText || "").toLowerCase();
  const pfx = context ? `${context}: ` : "";
  if (low.includes("invalid_grant")) {
    return `${pfx}Google OAuth refresh token expired or revoked. Re-run blogger_configure with a fresh refresh_token.`;
  }
  if (status === 403 && (low.includes("accessnotconfigured") || low.includes("has not been used"))) {
    return `${pfx}Blogger API v3 is not enabled in Google Cloud Console. Enable it at https://console.cloud.google.com/apis/library/blogger.googleapis.com.`;
  }
  if (status === 404) {
    return `${pfx}Resource not found on Blogger (HTTP 404). Call list_blogs, list_posts, or list_pages to verify the ID.`;
  }
  if (status === 429) {
    return `${pfx}Google Blogger API rate limit reached (HTTP 429) after retries. Wait 60 seconds and retry.`;
  }
  return `${pfx}Google API error (HTTP ${status}): ${String(rawText || "").slice(0, 300)}`;
}

async function fetchWithRetry(url, init = {}, maxRetries = 3, idempotent = null) {
  const method = String((init && init.method) || "GET").toUpperCase();
  const canRetry = SAFE_RETRY_METHODS.has(method) || idempotent === true;
  const effectiveRetries = canRetry ? Math.max(0, maxRetries) : 0;
  let attempt = 0;
  while (attempt <= effectiveRetries) {
    try {
      const resp = await fetch(url, init);
      if (RETRYABLE_CODES.has(resp.status) && attempt < effectiveRetries) {
        const ra = Number(resp.headers.get("retry-after") || 0);
        const delayMs = ra > 0 ? Math.min(ra * 1000, 15000) : Math.round(600 * Math.pow(2, attempt) + Math.random() * 150);
        await sleep(delayMs);
        attempt++;
        continue;
      }
      return resp;
    } catch (err) {
      if (attempt < effectiveRetries) {
        await sleep(Math.round(600 * Math.pow(2, attempt)));
        attempt++;
        continue;
      }
      throw err;
    }
  }
  throw new Error("Request failed after retries.");
}

async function getConfig() {
  const res = await chrome.storage.local.get([STORAGE_KEYS.CONFIG]);
  const cfg = res[STORAGE_KEYS.CONFIG] || {};
  return {
    blog_id: String(cfg.blog_id || "").trim(),
    github_token: String(cfg.github_token || "").trim(),
    github_repo: String(cfg.github_repo || "").trim(),
    github_branch: String(cfg.github_branch || "main").trim() || "main",
    blog_domains: Array.isArray(cfg.blog_domains) && cfg.blog_domains.length
      ? cfg.blog_domains.map((d) => String(d).trim().toLowerCase().replace(/^\.+/, "")).filter(Boolean)
      : ["blogspot.com"],
  };
}

async function resolveBlogId(args) {
  const cfg = await getConfig();
  const bid = String((args && args.blog_id) || cfg.blog_id || "").trim();
  if (!bid) {
    throw new Error("BLOGGER_BLOG_ID is not configured. Call list_blogs to discover your Blog ID, then blogger_configure.");
  }
  return bid;
}

async function getAccessToken(forceRefresh = false) {
  const res = await chrome.storage.local.get([STORAGE_KEYS.TOKEN]);
  const tok = res[STORAGE_KEYS.TOKEN];
  if (!tok || !tok.client_id || !tok.client_secret || !tok.refresh_token) {
    throw new Error("Google Blogger OAuth credentials are not configured. Call blogger_configure first.");
  }
  const nowSec = Date.now() / 1000;
  if (forceRefresh || !tok.access_token || nowSec >= (Number(tok.expires_at) || 0)) {
    const safeTokenUri = validateGoogleTokenUri(tok.token_uri || ALLOWED_GOOGLE_TOKEN_URI);
    const form = new URLSearchParams({
      client_id: tok.client_id,
      client_secret: tok.client_secret,
      refresh_token: tok.refresh_token,
      grant_type: "refresh_token",
    });
    const resp = await fetchWithRetry(safeTokenUri, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: form.toString(),
      redirect: "error",
    }, 0, false);
    const txt = await resp.text();
    if (!resp.ok) throw new Error(formatGoogleError(resp.status, txt, "OAuth token refresh"));
    const fresh = JSON.parse(txt);
    tok.access_token = fresh.access_token;
    tok.expires_at = nowSec + Number(fresh.expires_in || 3600) - 60;
    await chrome.storage.local.set({ [STORAGE_KEYS.TOKEN]: tok });
  }
  return tok.access_token;
}

async function bloggerApi(method, path, payload = undefined, context = "Blogger API") {
  let token = await getAccessToken(false);
  for (const refreshed of [false, true]) {
    const headers = { Authorization: `Bearer ${token}` };
    const init = { method, headers, redirect: "error" };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(payload);
    }
    const resp = await fetchWithRetry(`${API_BASE}${path}`, init);
    const txt = await resp.text();
    if (resp.status === 401 && !refreshed) {
      token = await getAccessToken(true);
      continue;
    }
    if (resp.ok) {
      return txt.trim() ? JSON.parse(txt) : {};
    }
    throw new Error(formatGoogleError(resp.status, txt, context));
  }
  throw new Error("Unauthorized (HTTP 401)");
}

async function fetchAllBloggerPosts(blogId, statusQuery = "status=LIVE&status=SCHEDULED", fetchBodies = false, maxPages = 15) {
  const items = [];
  let pageToken = null;
  let pages = 0;
  const fbStr = fetchBodies ? "true" : "false";
  while (pages < maxPages) {
    pages++;
    let path = `/blogs/${encodeURIComponent(blogId)}/posts?maxResults=50&fetchBodies=${fbStr}&${statusQuery}&view=ADMIN`;
    if (pageToken) path += `&pageToken=${encodeURIComponent(pageToken)}`;
    const payload = await bloggerApi("GET", path, undefined, "Fetch posts");
    if (Array.isArray(payload.items)) items.push(...payload.items);
    pageToken = payload.nextPageToken || null;
    if (!pageToken) break;
  }
  return items;
}

async function uploadBytesToGitHub(rawBytes, safeName, commitMsg) {
  const cfg = await getConfig();
  if (!cfg.github_token || !cfg.github_repo) {
    throw new Error("github_token and github_repo must be configured via blogger_configure first.");
  }
  const remotePath = `images/${nowStamp(true)}_${safeName}`;
  const resp = await fetchWithRetry(`https://api.github.com/repos/${cfg.github_repo}/contents/${remotePath}`, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${cfg.github_token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
      "User-Agent": `msa-blogger-mcp-antigem/${VERSION}`,
    },
    body: JSON.stringify({
      message: commitMsg,
      content: bytesToBase64(rawBytes),
      branch: cfg.github_branch,
    }),
    redirect: "error",
  }, 0, false);
  const txt = await resp.text();
  if (resp.status === 200 || resp.status === 201) {
    return `https://cdn.jsdelivr.net/gh/${cfg.github_repo}@${cfg.github_branch}/${remotePath}`;
  }
  throw new Error(`GitHub upload failed (${resp.status}): ${txt}`);
}

async function handleTool(tool, args) {
  const a = args && typeof args === "object" ? args : {};

  if (tool === "blogger_status") {
    const cfg = await getConfig();
    const store = await chrome.storage.local.get([STORAGE_KEYS.TOKEN, STORAGE_KEYS.MEMORY, STORAGE_KEYS.FB_SHARED]);
    const tok = store[STORAGE_KEYS.TOKEN] || {};
    return {
      version: VERSION,
      blog_id_set: Boolean(cfg.blog_id),
      blog_id: cfg.blog_id || null,
      oauth_configured: Boolean(tok.client_id && tok.client_secret && tok.refresh_token),
      github_configured: Boolean(cfg.github_token && cfg.github_repo),
      github_repo: cfg.github_repo || null,
      github_branch: cfg.github_branch,
      blog_domains: cfg.blog_domains,
      memory_chars: String(store[STORAGE_KEYS.MEMORY] || "").length,
      fb_shared_count: Object.keys(store[STORAGE_KEYS.FB_SHARED] || {}).length,
    };
  }

  if (tool === "blogger_configure") {
    const store = await chrome.storage.local.get([STORAGE_KEYS.CONFIG, STORAGE_KEYS.TOKEN]);
    const cfg = Object.assign({}, store[STORAGE_KEYS.CONFIG] || {});
    const tok = Object.assign({}, store[STORAGE_KEYS.TOKEN] || {});
    const imported = [];

    if (typeof a.import_from_dir === "string" && a.import_from_dir.trim()) {
      const base = a.import_from_dir.trim().replace(/\/+$/, "");
      for (const envFile of [".env", "config.env"]) {
        try {
          const envTxt = await chrome.antigem.readFile({ path: `${base}/${envFile}`, encoding: "utf8" });
          const envMap = parseDotEnv(envTxt);
          if (envMap.BLOGGER_BLOG_ID) cfg.blog_id = envMap.BLOGGER_BLOG_ID;
          if (envMap.GITHUB_TOKEN) cfg.github_token = envMap.GITHUB_TOKEN;
          if (envMap.GITHUB_REPO) cfg.github_repo = envMap.GITHUB_REPO;
          if (envMap.GITHUB_BRANCH) cfg.github_branch = envMap.GITHUB_BRANCH;
          if (envMap.BLOGGER_BLOG_DOMAINS) {
            cfg.blog_domains = envMap.BLOGGER_BLOG_DOMAINS.split(",").map((s) => s.trim()).filter(Boolean);
          }
          imported.push(envFile);
        } catch (_) {}
      }
      try {
        const tokTxt = await chrome.antigem.readFile({ path: `${base}/token.json`, encoding: "utf8" });
        Object.assign(tok, JSON.parse(tokTxt));
        imported.push("token.json");
      } catch (_) {}
      try {
        const memTxt = await chrome.antigem.readFile({ path: `${base}/BLOGGER_MEMORY.md`, encoding: "utf8" });
        if (memTxt.trim()) {
          await chrome.storage.local.set({ [STORAGE_KEYS.MEMORY]: memTxt });
          imported.push("BLOGGER_MEMORY.md");
        }
      } catch (_) {}
      try {
        const fbTxt = await chrome.antigem.readFile({ path: `${base}/fb_shared.json`, encoding: "utf8" });
        const parsedFb = JSON.parse(fbTxt);
        if (parsedFb && typeof parsedFb === "object") {
          await chrome.storage.local.set({ [STORAGE_KEYS.FB_SHARED]: parsedFb });
          imported.push("fb_shared.json");
        }
      } catch (_) {}
    }

    if (typeof a.blog_id === "string" && a.blog_id.trim()) cfg.blog_id = a.blog_id.trim();
    if (typeof a.github_token === "string" && a.github_token.trim()) cfg.github_token = a.github_token.trim();
    if (typeof a.github_repo === "string" && a.github_repo.trim()) cfg.github_repo = a.github_repo.trim();
    if (typeof a.github_branch === "string" && a.github_branch.trim()) cfg.github_branch = a.github_branch.trim();
    if (Array.isArray(a.blog_domains) && a.blog_domains.length) {
      cfg.blog_domains = a.blog_domains.map((d) => String(d).trim().toLowerCase()).filter(Boolean);
    }
    if (typeof a.client_id === "string" && a.client_id.trim()) tok.client_id = a.client_id.trim();
    if (typeof a.client_secret === "string" && a.client_secret.trim()) tok.client_secret = a.client_secret.trim();
    if (typeof a.refresh_token === "string" && a.refresh_token.trim()) {
      tok.refresh_token = a.refresh_token.trim();
      tok.expires_at = 0;
    }
    if (typeof a.token_uri === "string" && a.token_uri.trim()) {
      tok.token_uri = validateGoogleTokenUri(a.token_uri.trim());
    }
    if (!tok.token_uri) tok.token_uri = ALLOWED_GOOGLE_TOKEN_URI;
    else tok.token_uri = validateGoogleTokenUri(tok.token_uri);

    await chrome.storage.local.set({ [STORAGE_KEYS.CONFIG]: cfg, [STORAGE_KEYS.TOKEN]: tok });
    return {
      saved: true,
      imported_files: imported,
      blog_id_set: Boolean(cfg.blog_id),
      oauth_configured: Boolean(tok.client_id && tok.client_secret && tok.refresh_token),
      github_configured: Boolean(cfg.github_token && cfg.github_repo),
      blog_domains: cfg.blog_domains || ["blogspot.com"],
    };
  }

  // --- Blog Discovery ---
  if (tool === "list_blogs") {
    const data = await bloggerApi("GET", "/users/self/blogs", undefined, "List blogs");
    const blogs = (data.items || []).map((b) => ({
      blog_id: String(b.id || ""),
      name: b.name || "",
      url: b.url || "",
      status: b.status || "",
      posts_count: Number((b.posts && b.posts.totalItems) || 0),
      pages_count: Number((b.pages && b.pages.totalItems) || 0),
      updated: b.updated || "",
    }));
    return { count: blogs.length, blogs };
  }

  if (tool === "get_blog_info") {
    const blogUrl = String(a.blog_url || "").trim();
    let data;
    if (blogUrl) {
      data = await bloggerApi("GET", `/blogs/byurl?url=${encodeURIComponent(blogUrl)}&view=ADMIN`, undefined, "Get blog by URL");
    } else {
      const bid = await resolveBlogId(a);
      data = await bloggerApi("GET", `/blogs/${encodeURIComponent(bid)}?view=ADMIN`, undefined, "Get blog info");
    }
    return {
      blog_id: String(data.id || ""),
      name: data.name || "",
      description: data.description || "",
      url: data.url || "",
      published: data.published || "",
      updated: data.updated || "",
      posts_count: Number((data.posts && data.posts.totalItems) || 0),
      pages_count: Number((data.pages && data.pages.totalItems) || 0),
      locale: data.locale || {},
    };
  }

  // --- Post Management ---
  if (tool === "list_posts") {
    const bid = await resolveBlogId(a);
    const stOpt = String(a.status || "all").toLowerCase();
    const statuses = stOpt === "all" ? ["LIVE", "DRAFT", "SCHEDULED"] : [stOpt.toUpperCase()];
    const maxR = Math.max(1, Math.min(Number(a.max_results || 10), 50));
    const incBody = Boolean(a.include_body);
    const orderBy = String(a.order_by || "published").toLowerCase();
    const q = [`maxResults=${maxR}`, `fetchBodies=${incBody ? "true" : "false"}`, `orderBy=${encodeURIComponent(orderBy)}`, "view=ADMIN"];
    for (const st of statuses) q.push(`status=${st}`);
    if (typeof a.labels === "string" && a.labels.trim()) q.push(`labels=${encodeURIComponent(a.labels.trim())}`);
    if (typeof a.page_token === "string" && a.page_token.trim()) q.push(`pageToken=${encodeURIComponent(a.page_token.trim())}`);
    const data = await bloggerApi("GET", `/blogs/${encodeURIComponent(bid)}/posts?${q.join("&")}`, undefined, "List posts");
    const posts = (data.items || []).map((p) => compactPost(p, incBody, false, bid));
    const out = { count: posts.length, posts };
    if (data.nextPageToken) out.next_page_token = data.nextPageToken;
    return out;
  }

  if (tool === "search_posts") {
    const bid = await resolveBlogId(a);
    const query = String(a.query || "").trim();
    if (!query) throw new Error("query is required.");
    const maxR = Math.max(1, Math.min(Number(a.max_results || 10), 50));
    const incBody = Boolean(a.include_body);
    const orderBy = String(a.order_by || "published").toLowerCase();
    const data = await bloggerApi(
      "GET",
      `/blogs/${encodeURIComponent(bid)}/posts/search?q=${encodeURIComponent(query)}&orderBy=${encodeURIComponent(orderBy)}&fetchBodies=${incBody ? "true" : "false"}`,
      undefined,
      "Search posts"
    );
    const posts = (data.items || []).slice(0, maxR).map((p) => compactPost(p, incBody, false, bid));
    return { query, count: posts.length, posts };
  }

  if (tool === "get_post") {
    const bid = await resolveBlogId(a);
    const pid = String(a.post_id || "").trim();
    let ppath = String(a.path || "").trim();
    if (!pid && !ppath) throw new Error("Provide either post_id or path.");
    const incBody = a.include_body !== false;
    const verbose = Boolean(a.verbose);
    let endpoint;
    if (pid) endpoint = `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(pid)}?view=ADMIN`;
    else {
      if (!ppath.startsWith("/")) ppath = "/" + ppath;
      endpoint = `/blogs/${encodeURIComponent(bid)}/posts/bypath?path=${encodeURIComponent(ppath)}&view=ADMIN`;
    }
    const data = await bloggerApi("GET", endpoint, undefined, "Get post");
    return compactPost(data, incBody, verbose, bid);
  }

  if (tool === "create_post") {
    const bid = await resolveBlogId(a);
    if (!a.title || !a.html_content) throw new Error("title and html_content are required.");
    const isDraft = a.is_draft !== false;
    const pubDate = String(a.publish_date_iso || "").trim();
    const dryRun = Boolean(a.dry_run);
    const initialDraft = pubDate ? true : isDraft;
    const endpoint = `/blogs/${encodeURIComponent(bid)}/posts?isDraft=${initialDraft ? "true" : "false"}`;
    const body = { kind: "blogger#post", title: String(a.title), content: sanitizeBloggerHtml(String(a.html_content)) };
    if (Array.isArray(a.labels)) body.labels = a.labels;
    if (typeof a.custom_meta_data === "string") body.customMetaData = a.custom_meta_data;
    if (typeof a.reader_comments === "string") body.readerComments = a.reader_comments;

    if (dryRun) {
      return {
        dry_run: true,
        action: "create_post",
        method: "POST",
        endpoint,
        will_schedule_for: pubDate || null,
        effective_status: pubDate ? "SCHEDULED" : (isDraft ? "DRAFT" : "LIVE"),
        payload_summary: { title: body.title, content_length: body.content.length, labels: body.labels || [], is_draft: isDraft },
      };
    }

    let post = await bloggerApi("POST", endpoint, body, "Create post");
    if (pubDate) {
      post = await bloggerApi(
        "POST",
        `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(post.id)}/publish?publishDate=${encodeURIComponent(pubDate)}`,
        undefined,
        "Schedule post"
      );
    }
    return compactPost(post, false, true, bid);
  }

  if (tool === "update_post") {
    const bid = await resolveBlogId(a);
    const pid = String(a.post_id || "").trim();
    if (!pid) throw new Error("post_id is required.");
    const patch = {};
    if (a.title !== undefined) patch.title = String(a.title);
    if (a.html_content !== undefined) patch.content = sanitizeBloggerHtml(String(a.html_content));
    if (Array.isArray(a.labels)) patch.labels = a.labels;
    if (typeof a.published === "string" && a.published.trim()) patch.published = a.published.trim();
    if (typeof a.custom_meta_data === "string") patch.customMetaData = a.custom_meta_data;
    if (typeof a.reader_comments === "string") patch.readerComments = a.reader_comments;
    if (!Object.keys(patch).length) throw new Error("Provide at least one field to update.");

    const endpoint = `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(pid)}`;
    if (a.dry_run) {
      const summary = Object.assign({}, patch);
      if (summary.content) summary.content = `<${summary.content.length} chars>`;
      return { dry_run: true, action: "update_post", method: "PATCH", endpoint, post_id: pid, patched_fields_only: summary, omitted_fields_preserved: true };
    }
    const updated = await bloggerApi("PATCH", endpoint, patch, `Update post ${pid}`);
    return compactPost(updated, false, true, bid);
  }

  if (tool === "publish_post") {
    const bid = await resolveBlogId(a);
    const pid = String(a.post_id || "").trim();
    if (!pid) throw new Error("post_id is required.");
    const pubDate = String(a.publish_date_iso || "").trim();
    let endpoint = `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(pid)}/publish`;
    if (pubDate) endpoint += `?publishDate=${encodeURIComponent(pubDate)}`;
    if (a.dry_run) return { dry_run: true, action: "publish_post", method: "POST", endpoint, post_id: pid, publish_date_iso: pubDate || "IMMEDIATE" };
    const pub = await bloggerApi("POST", endpoint, undefined, `Publish post ${pid}`);
    return compactPost(pub, false, true, bid);
  }

  if (tool === "revert_post_to_draft") {
    const bid = await resolveBlogId(a);
    const pid = String(a.post_id || "").trim();
    if (!pid) throw new Error("post_id is required.");
    const endpoint = `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(pid)}/revert`;
    if (a.dry_run) return { dry_run: true, action: "revert_post_to_draft", method: "POST", endpoint, post_id: pid };
    const rev = await bloggerApi("POST", endpoint, undefined, `Revert post ${pid}`);
    return compactPost(rev, false, true, bid);
  }

  if (tool === "delete_post") {
    const bid = await resolveBlogId(a);
    const pid = String(a.post_id || "").trim();
    if (!pid) throw new Error("post_id is required.");
    const useTrash = Boolean(a.use_trash);
    let endpoint = `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(pid)}`;
    if (useTrash) endpoint += "?useTrash=true";
    if (a.dry_run) return { dry_run: true, action: "delete_post", method: "DELETE", endpoint, post_id: pid, use_trash: useTrash, confirm_provided: Boolean(a.confirm) };
    if (!a.confirm) throw new Error("Safety guardrail blocked delete_post: Re-run with confirm: true (or dry_run: true to preview).");
    await bloggerApi("DELETE", endpoint, undefined, `Delete post ${pid}`);
    return { deleted: true, post_id: pid, moved_to_trash: useTrash };
  }

  // --- Page Management ---
  if (tool === "list_pages") {
    const bid = await resolveBlogId(a);
    const stOpt = String(a.status || "all").toLowerCase();
    const statuses = stOpt === "all" ? ["LIVE", "DRAFT"] : [stOpt.toUpperCase()];
    const maxR = Math.max(1, Math.min(Number(a.max_results || 20), 50));
    const incBody = Boolean(a.include_body);
    const q = [`maxResults=${maxR}`, `fetchBodies=${incBody ? "true" : "false"}`, "view=ADMIN"];
    for (const st of statuses) q.push(`status=${st}`);
    if (typeof a.page_token === "string" && a.page_token.trim()) q.push(`pageToken=${encodeURIComponent(a.page_token.trim())}`);
    const data = await bloggerApi("GET", `/blogs/${encodeURIComponent(bid)}/pages?${q.join("&")}`, undefined, "List pages");
    const pages = (data.items || []).map((pg) => compactPage(pg, incBody, bid));
    const out = { count: pages.length, pages };
    if (data.nextPageToken) out.next_page_token = data.nextPageToken;
    return out;
  }

  if (tool === "get_page") {
    const bid = await resolveBlogId(a);
    const pgId = String(a.page_id || "").trim();
    if (!pgId) throw new Error("page_id is required.");
    const data = await bloggerApi("GET", `/blogs/${encodeURIComponent(bid)}/pages/${encodeURIComponent(pgId)}?view=ADMIN`, undefined, "Get page");
    return compactPage(data, a.include_body !== false, bid);
  }

  if (tool === "create_page") {
    const bid = await resolveBlogId(a);
    if (!a.title || !a.html_content) throw new Error("title and html_content are required.");
    const isDraft = a.is_draft !== false;
    const endpoint = `/blogs/${encodeURIComponent(bid)}/pages?isDraft=${isDraft ? "true" : "false"}`;
    const body = { kind: "blogger#page", title: String(a.title), content: sanitizeBloggerHtml(String(a.html_content)) };
    if (a.dry_run) return { dry_run: true, action: "create_page", method: "POST", endpoint, effective_status: isDraft ? "DRAFT" : "LIVE", payload_summary: { title: body.title, content_length: body.content.length } };
    const created = await bloggerApi("POST", endpoint, body, "Create page");
    return compactPage(created, false, bid);
  }

  if (tool === "update_page") {
    const bid = await resolveBlogId(a);
    const pgId = String(a.page_id || "").trim();
    if (!pgId) throw new Error("page_id is required.");
    const patch = {};
    if (a.title !== undefined) patch.title = String(a.title);
    if (a.html_content !== undefined) patch.content = sanitizeBloggerHtml(String(a.html_content));
    const qs = a.publish === true ? "?publish=true" : (a.revert === true ? "?revert=true" : "");
    if (!Object.keys(patch).length && !qs) throw new Error("Provide title, html_content, publish, or revert.");
    const endpoint = `/blogs/${encodeURIComponent(bid)}/pages/${encodeURIComponent(pgId)}${qs}`;
    if (a.dry_run) {
      const summary = Object.assign({}, patch);
      if (summary.content) summary.content = `<${summary.content.length} chars>`;
      return { dry_run: true, action: "update_page", method: "PATCH", endpoint, page_id: pgId, patched_fields_only: summary };
    }
    const updated = await bloggerApi("PATCH", endpoint, patch, `Update page ${pgId}`);
    return compactPage(updated, false, bid);
  }

  if (tool === "delete_page") {
    const bid = await resolveBlogId(a);
    const pgId = String(a.page_id || "").trim();
    if (!pgId) throw new Error("page_id is required.");
    const useTrash = Boolean(a.use_trash);
    let endpoint = `/blogs/${encodeURIComponent(bid)}/pages/${encodeURIComponent(pgId)}`;
    if (useTrash) endpoint += "?useTrash=true";
    if (a.dry_run) return { dry_run: true, action: "delete_page", method: "DELETE", endpoint, page_id: pgId, use_trash: useTrash, confirm_provided: Boolean(a.confirm) };
    if (!a.confirm) throw new Error("Safety guardrail blocked delete_page: Re-run with confirm: true (or dry_run: true to preview).");
    await bloggerApi("DELETE", endpoint, undefined, `Delete page ${pgId}`);
    return { deleted: true, page_id: pgId, moved_to_trash: useTrash };
  }

  // --- Content Utilities ---
  if (tool === "list_labels") {
    const bid = await resolveBlogId(a);
    const stOpt = String(a.status || "all").toLowerCase();
    const sq = stOpt === "all" ? "status=LIVE&status=DRAFT&status=SCHEDULED" : `status=${stOpt.toUpperCase()}`;
    const items = await fetchAllBloggerPosts(bid, sq, false, 10);
    const counts = new Map();
    for (const p of items) {
      for (const lb of (p.labels || [])) {
        const s = String(lb).trim();
        if (s) counts.set(s, (counts.get(s) || 0) + 1);
      }
    }
    const ranked = Array.from(counts.entries())
      .sort((x, y) => (y[1] - x[1]) || x[0].localeCompare(y[0]))
      .map(([label, post_count]) => ({ label, post_count }));
    return { posts_scanned: items.length, unique_labels_count: ranked.length, labels: ranked };
  }

  if (tool === "list_comments") {
    const bid = await resolveBlogId(a);
    const pid = String(a.post_id || "").trim();
    const stOpt = String(a.status || "live").toUpperCase();
    const maxR = Math.max(1, Math.min(Number(a.max_results || 20), 50));
    const q = [`maxResults=${maxR}`, "fetchBodies=true", `status=${stOpt}`];
    if (pid) q.push("view=ADMIN");
    if (typeof a.page_token === "string" && a.page_token.trim()) q.push(`pageToken=${encodeURIComponent(a.page_token.trim())}`);
    const base = pid ? `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(pid)}/comments` : `/blogs/${encodeURIComponent(bid)}/comments`;
    const data = await bloggerApi("GET", `${base}?${q.join("&")}`, undefined, "List comments");
    const comments = (data.items || []).map((c) => ({
      comment_id: String(c.id || ""),
      post_id: String((c.post && c.post.id) || pid),
      status: c.status || "LIVE",
      author: (c.author && c.author.displayName) || "Anonymous",
      published: c.published || "",
      updated: c.updated || "",
      text: extractPostMediaAndSummary(c.content || "", 500).excerpt,
    }));
    const out = { count: comments.length, comments };
    if (data.nextPageToken) out.next_page_token = data.nextPageToken;
    return out;
  }

  // --- Backward-Compatible Legacy Tools ---
  if (tool === "create_blogger_post") {
    const bid = await resolveBlogId(a);
    if (!a.title || !a.html_content) throw new Error("title and html_content are required.");
    if (a.dry_run) return await handleTool("create_post", Object.assign({}, a, { is_draft: true, dry_run: true }));
    const body = { kind: "blogger#post", title: a.title, content: sanitizeBloggerHtml(a.html_content) };
    if (Array.isArray(a.labels) && a.labels.length) body.labels = a.labels;
    const post = await bloggerApi("POST", `/blogs/${encodeURIComponent(bid)}/posts?isDraft=true`, body, "Create draft");
    const postId = post.id;
    const editUrl = `https://www.blogger.com/blog/post/edit/${bid}/${postId}`;
    if (typeof a.publish_date_iso === "string" && a.publish_date_iso.trim()) {
      const pubDate = a.publish_date_iso.trim();
      const scheduled = await bloggerApi(
        "POST",
        `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(postId)}/publish?publishDate=${encodeURIComponent(pubDate)}`,
        undefined,
        "Schedule draft"
      );
      return `Post scheduled successfully!\nPost ID: ${postId}\nEdit URL: ${editUrl}\nScheduled Time: ${pubDate}\nURL: ${scheduled.url || "N/A"}`;
    }
    return `Draft saved successfully!\nPost ID: ${postId}\nEdit URL: ${editUrl}`;
  }

  if (tool === "schedule_blogger_post") {
    const bid = await resolveBlogId(a);
    const postId = String(a.post_id || "").trim();
    const pubDate = String(a.publish_date_iso || "").trim();
    if (!postId || !pubDate) throw new Error("Both post_id and publish_date_iso are required.");
    const scheduled = await bloggerApi(
      "POST",
      `/blogs/${encodeURIComponent(bid)}/posts/${encodeURIComponent(postId)}/publish?publishDate=${encodeURIComponent(pubDate)}`,
      undefined,
      "Schedule post"
    );
    return `Draft scheduled successfully!\nPost ID: ${postId}\nScheduled Time: ${pubDate}\nURL: ${scheduled.url || "N/A"}`;
  }

  if (tool === "list_recent_posts") {
    const bid = await resolveBlogId(a);
    const maxResults = Math.max(1, Math.min(Number(a.max_results || 5), 50));
    const data = await bloggerApi(
      "GET",
      `/blogs/${encodeURIComponent(bid)}/posts?maxResults=${maxResults}&fetchBodies=false&status=LIVE&status=DRAFT&status=SCHEDULED&view=ADMIN`,
      undefined,
      "List recent posts"
    );
    const items = data.items || [];
    if (!items.length) return "No posts found.";
    return items.map((p) => `- [${p.status}] ${p.title} (ID: ${p.id}, Date: ${p.published || "Draft"}, URL: ${p.url || "N/A"})`).join("\n");
  }

  // --- CDN, Memory & Social Audit ---
  if (tool === "upload_image") {
    if (typeof a.image_path !== "string" || !a.image_path.trim()) throw new Error("image_path is required.");
    const rawPath = a.image_path.trim();
    const b64 = await chrome.antigem.readFile({ path: rawPath, encoding: "base64" });
    const rawBytes = base64ToBytes(b64);
    if (rawBytes.length > MAX_IMAGE_BYTES) throw new Error("Image exceeds maximum allowed size of 10 MB.");
    const fmt = detectImageFormat(rawBytes);
    if (!fmt) throw new Error("Unsupported or invalid image content (magic bytes must match PNG, JPEG, WebP, GIF, or valid SVG XML).");
    const extMap = { png: ".png", jpeg: ".jpg", webp: ".webp", gif: ".gif", svg: ".svg" };
    const baseName = (typeof a.filename === "string" && a.filename.trim()) ? a.filename.trim() : (rawPath.split("/").pop() || "image");
    const safeStem = baseName.replace(/\.[^.]+$/, "").replace(/[^a-zA-Z0-9._-]/g, "-") || "image";
    const safeName = `${safeStem}${extMap[fmt]}`;
    const cleanBytes = fmt === "svg" ? utf8ToBytes(cleanSvgCode(bytesToUtf8(rawBytes))) : stripImageMetadata(rawBytes);
    return await uploadBytesToGitHub(cleanBytes, safeName, `Upload cleaned image: ${safeName}`);
  }

  if (tool === "upload_svg_diagram") {
    if (typeof a.svg_code !== "string" || !a.svg_code.toLowerCase().includes("<svg")) throw new Error("Valid <svg>...</svg> markup is required.");
    const rawName = (typeof a.filename === "string" && a.filename.trim()) ? a.filename.trim() : "diagram.svg";
    let safeName = rawName.split("/").pop().replace(/[^a-zA-Z0-9._-]/g, "-");
    if (!safeName.toLowerCase().endsWith(".svg")) safeName += ".svg";
    return await uploadBytesToGitHub(utf8ToBytes(cleanSvgCode(a.svg_code)), safeName, `Upload SVG diagram: ${safeName}`);
  }

  if (tool === "read_blog_memory") {
    const res = await chrome.storage.local.get([STORAGE_KEYS.MEMORY]);
    const mem = String(res[STORAGE_KEYS.MEMORY] || "");
    return mem.trim() ? mem : "Blog memory is empty. Use update_blog_memory or append_blog_memory to populate it.";
  }

  if (tool === "append_blog_memory") {
    const entry = String(a.entry || "").trim();
    if (!entry) throw new Error("entry cannot be empty.");
    const res = await chrome.storage.local.get([STORAGE_KEYS.MEMORY]);
    const next = `${String(res[STORAGE_KEYS.MEMORY] || "")}\n\n### Memory Update (${nowStamp(false).slice(0, 16)})\n${entry}\n`;
    await chrome.storage.local.set({ [STORAGE_KEYS.MEMORY]: next });
    return `Appended memory entry cleanly (total length: ${next.length} chars).`;
  }

  if (tool === "update_blog_memory") {
    const content = String(a.content || "").trim();
    if (!content) throw new Error("content cannot be empty.");
    const res = await chrome.storage.local.get([STORAGE_KEYS.MEMORY]);
    await chrome.storage.local.set({ [STORAGE_KEYS.MEMORY_BAK]: String(res[STORAGE_KEYS.MEMORY] || ""), [STORAGE_KEYS.MEMORY]: content + "\n" });
    return `Updated blog memory (${content.length} chars; previous version backed up).`;
  }

  if (tool === "get_unshared_fb_posts") {
    const bid = await resolveBlogId(a);
    const limit = Math.max(1, Math.min(Number(a.limit || 50), 100));
    const sf = String(a.status_filter || "ALL").toUpperCase();
    const sq = sf === "LIVE" ? "status=LIVE" : (sf === "SCHEDULED" ? "status=SCHEDULED" : "status=LIVE&status=SCHEDULED");
    const store = await chrome.storage.local.get([STORAGE_KEYS.FB_SHARED]);
    const shared = store[STORAGE_KEYS.FB_SHARED] || {};
    const allItems = await fetchAllBloggerPosts(bid, sq, true, 10);
    const collected = [];
    for (const p of allItems) {
      const pid = String(p.id || "");
      if (!pid || Object.prototype.hasOwnProperty.call(shared, pid)) continue;
      const { featuredImg, isSvg, excerpt } = extractPostMediaAndSummary(p.content || "");
      collected.push({
        post_id: pid,
        status: p.status,
        title: p.title,
        url: p.url || "",
        published: p.published || "",
        labels: p.labels || [],
        featured_image_url: featuredImg,
        featured_image_is_svg: isSvg,
        summary_excerpt: excerpt,
      });
      if (collected.length >= limit) break;
    }
    collected.sort((x, y) => String(x.published || "").localeCompare(String(y.published || "")));
    return {
      total_already_shared: Object.keys(shared).length,
      unshared_count_returned: collected.length,
      live_count: collected.filter((x) => x.status === "LIVE").length,
      scheduled_count: collected.filter((x) => x.status === "SCHEDULED").length,
      posts: collected,
    };
  }

  if (tool === "audit_fb_blogger_urls") {
    if (!Array.isArray(a.urls) || !a.urls.length) throw new Error("Provide a non-empty array of URLs in 'urls'.");
    const bid = await resolveBlogId(a);
    const cfg = await getConfig();
    const activeItems = await fetchAllBloggerPosts(bid, "status=LIVE&status=SCHEDULED", false, 15);
    const activeByPath = new Map();
    for (const p of activeItems) {
      if (p.url) activeByPath.set(normalizeBlogUrl(p.url).path, { post_id: String(p.id || ""), title: p.title || "", status: p.status || "", url: p.url });
    }
    const results = [];
    for (const rawU of a.urls) {
      if (typeof rawU !== "string" || !rawU.trim()) continue;
      const { cleanUrl, host, path } = normalizeBlogUrl(rawU);
      const isOwn = cfg.blog_domains.some((d) => host === d || host.endsWith("." + d));
      if (!isOwn) { results.push({ input_url: rawU, action: "KEEP_NON_BLOGGER", reason: "External or non-blog URL (do not delete)." }); continue; }
      if (path === "/" || path.startsWith("/p/") || path.startsWith("/search")) { results.push({ input_url: rawU, action: "KEEP_STATIC_OR_HOME", reason: "Blog homepage or static page (do not delete)." }); continue; }
      if (activeByPath.has(path)) {
        const match = activeByPath.get(path);
        results.push({ input_url: rawU, action: "KEEP_ACTIVE_BLOGGER", post_id: match.post_id, title: match.title, status: match.status, reason: "Post is active on Blogger." });
        continue;
      }
      try {
        const resp = await fetchWithRetry(cleanUrl, { headers: { "User-Agent": `msa-blogger-mcp-antigem/${VERSION}` } }, 1);
        const body = await resp.text();
        const isDead = resp.status === 404 || resp.status === 410 || body.includes("Sorry, the page you were looking for in this blog does not exist");
        results.push({
          input_url: rawU,
          clean_url: cleanUrl,
          http_status: resp.status,
          action: isDead ? "DELETE_DEAD_BLOGGER_POST" : "REVIEW_MANUALLY",
          reason: isDead ? "Post no longer exists on Blogger (HTTP 404/410)." : "URL did not return 404; review before deleting.",
        });
      } catch (err) {
        results.push({ input_url: rawU, action: "REVIEW_MANUALLY", reason: `Verification failed (${err.message}); do not delete.` });
      }
    }
    return {
      delete_dead_blogger_count: results.filter((r) => r.action === "DELETE_DEAD_BLOGGER_POST").length,
      keep_active_blogger_count: results.filter((r) => r.action === "KEEP_ACTIVE_BLOGGER").length,
      keep_non_blogger_count: results.filter((r) => r.action === "KEEP_NON_BLOGGER" || r.action === "KEEP_STATIC_OR_HOME").length,
      results,
    };
  }

  if (tool === "download_image_for_fb") {
    const imageUrl = String(a.image_url || "").trim();
    if (!/^https?:\/\//i.test(imageUrl)) throw new Error("A valid http/https image_url is required.");
    const resp = await fetchWithRetry(imageUrl, { headers: { "User-Agent": `msa-blogger-mcp-antigem/${VERSION}` } });
    if (!resp.ok) throw new Error(`Image download failed (${resp.status})`);
    const ctype = (resp.headers.get("content-type") || "").toLowerCase();
    const rawBytes = new Uint8Array(await resp.arrayBuffer());
    if (ctype.includes("svg") || imageUrl.split("?")[0].toLowerCase().endsWith(".svg") || bytesToUtf8(rawBytes.subarray(0, 64)).trimStart().startsWith("<svg")) {
      throw new Error("Image is in SVG format. Social platforms require raster JPG/PNG/WebP images.");
    }
    let name = (typeof a.filename === "string" && a.filename.trim()) ? a.filename.trim() : (new URL(imageUrl).pathname.split("/").pop() || "fb_cover.jpg");
    name = name.replace(/[^a-zA-Z0-9._-]/g, "-");
    if (!/\.(jpg|jpeg|png|webp)$/i.test(name)) name += ctype.includes("png") ? ".png" : (ctype.includes("webp") ? ".webp" : ".jpg");
    const destDir = (typeof a.dest_dir === "string" && a.dest_dir.trim()) ? a.dest_dir.trim().replace(/\/+$/, "") : "~/.config/msa-blogger-mcp/fb_tmp";
    const destPath = `${destDir}/${nowStamp(true)}_${name}`;
    const saved = await chrome.antigem.writeFile({ path: destPath, data: bytesToBase64(stripImageMetadata(rawBytes)), encoding: "base64" });
    return saved.path || destPath;
  }

  if (tool === "mark_fb_shared") {
    const postId = String(a.post_id || "").trim();
    if (!postId) throw new Error("post_id is required.");
    const store = await chrome.storage.local.get([STORAGE_KEYS.FB_SHARED]);
    const shared = Object.assign({}, store[STORAGE_KEYS.FB_SHARED] || {});
    shared[postId] = {
      title: String(a.title || ""),
      blog_url: String(a.blog_url || ""),
      fb_scheduled_time: String(a.fb_scheduled_time || ""),
      marked_at: nowStamp(false),
    };
    await chrome.storage.local.set({ [STORAGE_KEYS.FB_SHARED]: shared });
    return `Post ID ${postId} recorded as shared (total shared: ${Object.keys(shared).length}).`;
  }

  throw new Error(`Unknown tool: ${tool}`);
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== "mcp_tool_call") return;
  handleTool(message.tool, message.args)
    .then((result) => {
      const text = typeof result === "string" ? result : JSON.stringify(result, null, 2);
      sendResponse({ content: [{ type: "text", text }] });
    })
    .catch((err) => {
      sendResponse({
        isError: true,
        content: [{ type: "text", text: err && err.message ? err.message : String(err) }],
      });
    });
  return true;
});
