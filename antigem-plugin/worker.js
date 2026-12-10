"use strict";

const STORAGE_KEYS = {
  CONFIG: "msa_blogger_config",
  TOKEN: "msa_blogger_token",
  MEMORY: "msa_blogger_memory",
  MEMORY_BAK: "msa_blogger_memory_bak",
  FB_SHARED: "msa_blogger_fb_shared",
};

const VERSION = "1.2.0";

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
    const slice = bytes.subarray(i, i + chunkSize);
    binary += String.fromCharCode.apply(null, slice);
  }
  return btoa(binary);
}

function base64ToBytes(b64) {
  const bin = atob(b64.replace(/\s+/g, ""));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    out[i] = bin.charCodeAt(i);
  }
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
  // PNG
  if (n >= 8 && data[0] === 0x89 && data[1] === 0x50 && data[2] === 0x4e && data[3] === 0x47) {
    const keep = new Set([
      "IHDR", "PLTE", "IDAT", "IEND",
      "tRNS", "gAMA", "cHRM", "sRGB", "iCCP", "bKGD", "pHYs",
      "acTL", "fcTL", "fdAT",
    ]);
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

  // JPEG
  if (n >= 2 && data[0] === 0xff && data[1] === 0xd8) {
    const dv = new DataView(data.buffer, data.byteOffset, data.byteLength);
    const chunks = [new Uint8Array([0xff, 0xd8])];
    let pos = 2;
    while (pos < n) {
      if (data[pos] !== 0xff) return data;
      while (pos < n && data[pos] === 0xff) pos++;
      if (pos >= n) break;
      const marker = data[pos++];
      if (marker === 0xd9) {
        chunks.push(new Uint8Array([0xff, 0xd9]));
        break;
      }
      if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd8)) {
        chunks.push(new Uint8Array([0xff, marker]));
        continue;
      }
      if (marker === 0xda) {
        chunks.push(new Uint8Array([0xff, 0xda]));
        chunks.push(data.subarray(pos));
        break;
      }
      if (pos + 2 > n) return data;
      const segLen = dv.getUint16(pos, false);
      const segEnd = pos + segLen;
      if (segLen < 2 || segEnd > n) return data;

      let strip = false;
      if (marker === 0xfe) {
        strip = true;
      } else if (marker === 0xe2) {
        const prefix = segEnd - (pos + 2) >= 12 ? asciiAt(data, pos + 2, 12) : "";
        if (prefix !== "ICC_PROFILE\x00") strip = true;
      } else if (marker >= 0xe1 && marker <= 0xef && marker !== 0xee) {
        strip = true;
      }
      if (!strip) {
        chunks.push(new Uint8Array([0xff, marker]));
        chunks.push(data.subarray(pos, segEnd));
      }
      pos = segEnd;
    }
    return concatChunks(chunks);
  }

  // WebP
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
        } else {
          bodyParts.push(data.subarray(pos, chunkEnd));
        }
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
  out = out.replace(/<!--[\s\S]*?-->/g, "");
  out = out.replace(/<metadata\b[^>]*>[\s\S]*?<\/metadata>/gi, "");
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

function extractPostMediaAndSummary(htmlContent) {
  const htmlStr = String(htmlContent || "");
  const imgs = [];
  const imgRe = /<img[^>]+src=["']([^"']+)["']/gi;
  let m;
  while ((m = imgRe.exec(htmlStr)) !== null) {
    imgs.push(m[1]);
  }
  let featuredImg = "";
  let isSvg = false;
  for (const u of imgs) {
    const cleanU = u.split("?")[0].toLowerCase();
    if (/\.(jpg|jpeg|png|webp)$/.test(cleanU)) {
      featuredImg = u;
      isSvg = false;
      break;
    }
  }
  if (!featuredImg && imgs.length > 0) {
    featuredImg = imgs[0];
    isSvg = featuredImg.split("?")[0].toLowerCase().endsWith(".svg");
  }

  let clean = htmlStr.replace(/<(style|script)\b[^>]*>[\s\S]*?<\/\1>/gi, " ");
  clean = clean.replace(/<[^>]+>/g, " ");
  clean = decodeHtmlEntities(clean).replace(/\s+/g, " ").trim();
  return { featuredImg, isSvg, excerpt: clean.slice(0, 600) };
}

function normalizeBlogUrl(rawUrl) {
  let u = String(rawUrl || "").trim();
  if (!/^https?:\/\//i.test(u)) u = "https://" + u;
  const parsed = new URL(u);
  const host = parsed.hostname.toLowerCase();
  let path = decodeURIComponent(parsed.pathname || "/").replace(/\/+$/, "") || "/";
  return { cleanUrl: `https://${host}${path}`, host, path };
}

function parseDotEnv(text) {
  const out = {};
  for (const rawLine of String(text || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const idx = line.indexOf("=");
    const k = line.slice(0, idx).trim();
    const v = line.slice(idx + 1).trim().replace(/^["']|["']$/g, "");
    out[k] = v;
  }
  return out;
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

async function getAccessToken() {
  const res = await chrome.storage.local.get([STORAGE_KEYS.TOKEN]);
  const tok = res[STORAGE_KEYS.TOKEN];
  if (!tok || !tok.client_id || !tok.client_secret || !tok.refresh_token) {
    throw new Error(
      "Google Blogger OAuth credentials are not configured. Call blogger_configure with client_id/client_secret/refresh_token or import_from_dir."
    );
  }
  const nowSec = Date.now() / 1000;
  if (!tok.access_token || nowSec >= (Number(tok.expires_at) || 0)) {
    const form = new URLSearchParams({
      client_id: tok.client_id,
      client_secret: tok.client_secret,
      refresh_token: tok.refresh_token,
      grant_type: "refresh_token",
    });
    const resp = await fetch(tok.token_uri || "https://oauth2.googleapis.com/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: form.toString(),
    });
    const txt = await resp.text();
    if (!resp.ok) {
      throw new Error(`OAuth token refresh failed (${resp.status}): ${txt}`);
    }
    const fresh = JSON.parse(txt);
    tok.access_token = fresh.access_token;
    tok.expires_at = nowSec + Number(fresh.expires_in || 3600) - 60;
    await chrome.storage.local.set({ [STORAGE_KEYS.TOKEN]: tok });
  }
  return tok.access_token;
}

async function fetchAllBloggerPosts(statusQuery = "status=LIVE&status=SCHEDULED", fetchBodies = false, maxPages = 15) {
  const cfg = await getConfig();
  if (!cfg.blog_id) throw new Error("BLOGGER_BLOG_ID is not configured. Call blogger_configure first.");
  const token = await getAccessToken();
  const items = [];
  let pageToken = null;
  let pages = 0;
  const fbStr = fetchBodies ? "true" : "false";

  while (pages < maxPages) {
    pages++;
    let url = `https://www.googleapis.com/blogger/v3/blogs/${encodeURIComponent(cfg.blog_id)}/posts?maxResults=50&fetchBodies=${fbStr}&${statusQuery}`;
    if (pageToken) url += `&pageToken=${encodeURIComponent(pageToken)}`;
    const resp = await fetch(url, { headers: { Authorization: `Bearer ${token}` } });
    const txt = await resp.text();
    if (!resp.ok) throw new Error(`Blogger fetch error (${resp.status}): ${txt}`);
    const payload = JSON.parse(txt);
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
  const encoded = bytesToBase64(rawBytes);
  const apiUrl = `https://api.github.com/repos/${cfg.github_repo}/contents/${remotePath}`;
  const resp = await fetch(apiUrl, {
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
      content: encoded,
      branch: cfg.github_branch,
    }),
  });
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
    const store = await chrome.storage.local.get([
      STORAGE_KEYS.TOKEN,
      STORAGE_KEYS.MEMORY,
      STORAGE_KEYS.FB_SHARED,
    ]);
    const tok = store[STORAGE_KEYS.TOKEN] || {};
    const mem = String(store[STORAGE_KEYS.MEMORY] || "");
    const shared = store[STORAGE_KEYS.FB_SHARED] || {};
    return {
      version: VERSION,
      blog_id_set: Boolean(cfg.blog_id),
      blog_id: cfg.blog_id || null,
      oauth_configured: Boolean(tok.client_id && tok.client_secret && tok.refresh_token),
      github_configured: Boolean(cfg.github_token && cfg.github_repo),
      github_repo: cfg.github_repo || null,
      github_branch: cfg.github_branch,
      blog_domains: cfg.blog_domains,
      memory_chars: mem.length,
      fb_shared_count: Object.keys(shared).length,
    };
  }

  if (tool === "blogger_configure") {
    const store = await chrome.storage.local.get([
      STORAGE_KEYS.CONFIG,
      STORAGE_KEYS.TOKEN,
      STORAGE_KEYS.MEMORY,
      STORAGE_KEYS.FB_SHARED,
    ]);
    const cfg = Object.assign({}, store[STORAGE_KEYS.CONFIG] || {});
    const tok = Object.assign({}, store[STORAGE_KEYS.TOKEN] || {});
    const imported = [];

    if (typeof a.import_from_dir === "string" && a.import_from_dir.trim()) {
      const base = a.import_from_dir.trim().replace(/\/+$/, "");
      try {
        const envTxt = await chrome.antigem.readFile({ path: `${base}/.env`, encoding: "utf8" });
        const envMap = parseDotEnv(envTxt);
        if (envMap.BLOGGER_BLOG_ID) cfg.blog_id = envMap.BLOGGER_BLOG_ID;
        if (envMap.GITHUB_TOKEN) cfg.github_token = envMap.GITHUB_TOKEN;
        if (envMap.GITHUB_REPO) cfg.github_repo = envMap.GITHUB_REPO;
        if (envMap.GITHUB_BRANCH) cfg.github_branch = envMap.GITHUB_BRANCH;
        if (envMap.BLOGGER_BLOG_DOMAINS) {
          cfg.blog_domains = envMap.BLOGGER_BLOG_DOMAINS.split(",").map((s) => s.trim()).filter(Boolean);
        }
        imported.push(".env");
      } catch (_) {}

      try {
        const tokTxt = await chrome.antigem.readFile({ path: `${base}/token.json`, encoding: "utf8" });
        const parsedTok = JSON.parse(tokTxt);
        Object.assign(tok, parsedTok);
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
    if (typeof a.token_uri === "string" && a.token_uri.trim()) tok.token_uri = a.token_uri.trim();
    if (!tok.token_uri) tok.token_uri = "https://oauth2.googleapis.com/token";

    await chrome.storage.local.set({
      [STORAGE_KEYS.CONFIG]: cfg,
      [STORAGE_KEYS.TOKEN]: tok,
    });

    return {
      saved: true,
      imported_files: imported,
      blog_id_set: Boolean(cfg.blog_id),
      oauth_configured: Boolean(tok.client_id && tok.client_secret && tok.refresh_token),
      github_configured: Boolean(cfg.github_token && cfg.github_repo),
      blog_domains: cfg.blog_domains || ["blogspot.com"],
    };
  }

  if (tool === "upload_image") {
    if (typeof a.image_path !== "string" || !a.image_path.trim()) {
      throw new Error("image_path is required.");
    }
    const rawPath = a.image_path.trim();
    const b64 = await chrome.antigem.readFile({ path: rawPath, encoding: "base64" });
    const rawBytes = base64ToBytes(b64);
    const baseName = (typeof a.filename === "string" && a.filename.trim())
      ? a.filename.trim()
      : (rawPath.split("/").pop() || "image.jpg");
    const safeName = baseName.replace(/[^a-zA-Z0-9._-]/g, "-");

    const cleanBytes = safeName.toLowerCase().endsWith(".svg")
      ? utf8ToBytes(cleanSvgCode(bytesToUtf8(rawBytes)))
      : stripImageMetadata(rawBytes);

    const cdnUrl = await uploadBytesToGitHub(cleanBytes, safeName, `Upload cleaned image: ${safeName}`);
    return cdnUrl;
  }

  if (tool === "upload_svg_diagram") {
    if (typeof a.svg_code !== "string" || !a.svg_code.toLowerCase().includes("<svg")) {
      throw new Error("Valid <svg>...</svg> markup is required in svg_code.");
    }
    const rawName = (typeof a.filename === "string" && a.filename.trim()) ? a.filename.trim() : "diagram.svg";
    let safeName = rawName.split("/").pop().replace(/[^a-zA-Z0-9._-]/g, "-");
    if (!safeName.toLowerCase().endsWith(".svg")) safeName += ".svg";
    const cleaned = cleanSvgCode(a.svg_code);
    return await uploadBytesToGitHub(utf8ToBytes(cleaned), safeName, `Upload SVG diagram: ${safeName}`);
  }

  if (tool === "read_blog_memory") {
    const res = await chrome.storage.local.get([STORAGE_KEYS.MEMORY]);
    const mem = String(res[STORAGE_KEYS.MEMORY] || "");
    if (!mem.trim()) {
      return "Blog memory is empty. Use update_blog_memory, append_blog_memory, or blogger_configure({import_from_dir: ...}) to populate it.";
    }
    return mem;
  }

  if (tool === "append_blog_memory") {
    const entry = String(a.entry || "").trim();
    if (!entry) throw new Error("entry cannot be empty.");
    const res = await chrome.storage.local.get([STORAGE_KEYS.MEMORY]);
    const prev = String(res[STORAGE_KEYS.MEMORY] || "");
    const next = `${prev}\n\n### Memory Update (${nowStamp(false).slice(0, 16)})\n${entry}\n`;
    await chrome.storage.local.set({ [STORAGE_KEYS.MEMORY]: next });
    return `Appended memory entry cleanly (total length: ${next.length} chars).`;
  }

  if (tool === "update_blog_memory") {
    const content = String(a.content || "").trim();
    if (!content) throw new Error("content cannot be empty.");
    const res = await chrome.storage.local.get([STORAGE_KEYS.MEMORY]);
    const prev = String(res[STORAGE_KEYS.MEMORY] || "");
    await chrome.storage.local.set({
      [STORAGE_KEYS.MEMORY_BAK]: prev,
      [STORAGE_KEYS.MEMORY]: content + "\n",
    });
    return `Updated blog memory (${content.length} chars; previous version backed up).`;
  }

  if (tool === "create_blogger_post") {
    const cfg = await getConfig();
    if (!cfg.blog_id) throw new Error("blog_id is not configured. Call blogger_configure first.");
    if (typeof a.title !== "string" || typeof a.html_content !== "string") {
      throw new Error("title and html_content strings are required.");
    }
    const token = await getAccessToken();
    const body = { kind: "blogger#post", title: a.title, content: a.html_content };
    if (Array.isArray(a.labels) && a.labels.length) body.labels = a.labels;

    const createResp = await fetch(
      `https://www.googleapis.com/blogger/v3/blogs/${encodeURIComponent(cfg.blog_id)}/posts?isDraft=true`,
      {
        method: "POST",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }
    );
    const createTxt = await createResp.text();
    if (!createResp.ok) throw new Error(`Blogger draft creation error (${createResp.status}): ${createTxt}`);

    const post = JSON.parse(createTxt);
    const postId = post.id;
    const editUrl = `https://www.blogger.com/blog/post/edit/${cfg.blog_id}/${postId}`;

    if (typeof a.publish_date_iso === "string" && a.publish_date_iso.trim()) {
      const pubDate = a.publish_date_iso.trim();
      const pubResp = await fetch(
        `https://www.googleapis.com/blogger/v3/blogs/${encodeURIComponent(cfg.blog_id)}/posts/${encodeURIComponent(postId)}/publish?publishDate=${encodeURIComponent(pubDate)}`,
        { method: "POST", headers: { Authorization: `Bearer ${token}` } }
      );
      const pubTxt = await pubResp.text();
      if (!pubResp.ok) {
        throw new Error(`Draft created (ID: ${postId}, Edit URL: ${editUrl}), but scheduling failed (${pubResp.status}): ${pubTxt}`);
      }
      const scheduled = JSON.parse(pubTxt);
      return `Post scheduled successfully!\nPost ID: ${postId}\nEdit URL: ${editUrl}\nScheduled Time: ${pubDate}\nURL: ${scheduled.url || "N/A"}`;
    }

    return `Draft saved successfully!\nPost ID: ${postId}\nEdit URL: ${editUrl}`;
  }

  if (tool === "schedule_blogger_post") {
    const cfg = await getConfig();
    if (!cfg.blog_id) throw new Error("blog_id is not configured. Call blogger_configure first.");
    const postId = String(a.post_id || "").trim();
    const pubDate = String(a.publish_date_iso || "").trim();
    if (!postId || !pubDate) throw new Error("Both post_id and publish_date_iso are required.");

    const token = await getAccessToken();
    const resp = await fetch(
      `https://www.googleapis.com/blogger/v3/blogs/${encodeURIComponent(cfg.blog_id)}/posts/${encodeURIComponent(postId)}/publish?publishDate=${encodeURIComponent(pubDate)}`,
      { method: "POST", headers: { Authorization: `Bearer ${token}` } }
    );
    const txt = await resp.text();
    if (!resp.ok) throw new Error(`Schedule error (${resp.status}): ${txt}`);
    const scheduled = JSON.parse(txt);
    return `Draft scheduled successfully!\nPost ID: ${postId}\nScheduled Time: ${pubDate}\nURL: ${scheduled.url || "N/A"}`;
  }

  if (tool === "list_recent_posts") {
    const cfg = await getConfig();
    if (!cfg.blog_id) throw new Error("blog_id is not configured. Call blogger_configure first.");
    const maxResults = Math.max(1, Math.min(Number(a.max_results || 5), 50));
    const token = await getAccessToken();
    const url = `https://www.googleapis.com/blogger/v3/blogs/${encodeURIComponent(cfg.blog_id)}/posts?maxResults=${maxResults}&status=LIVE&status=DRAFT&status=SCHEDULED`;
    const resp = await fetch(url, { headers: { Authorization: `Bearer ${token}` } });
    const txt = await resp.text();
    if (!resp.ok) throw new Error(`Blogger list error (${resp.status}): ${txt}`);
    const items = JSON.parse(txt).items || [];
    if (!items.length) return "No posts found.";
    return items
      .map((p) => `- [${p.status}] ${p.title} (ID: ${p.id}, Date: ${p.published || "Draft"}, URL: ${p.url || "N/A"})`)
      .join("\n");
  }

  if (tool === "get_unshared_fb_posts") {
    const limit = Math.max(1, Math.min(Number(a.limit || 50), 100));
    const statusFilter = String(a.status_filter || "ALL").toUpperCase();
    const statusQuery = statusFilter === "LIVE"
      ? "status=LIVE"
      : statusFilter === "SCHEDULED"
      ? "status=SCHEDULED"
      : "status=LIVE&status=SCHEDULED";

    const store = await chrome.storage.local.get([STORAGE_KEYS.FB_SHARED]);
    const shared = store[STORAGE_KEYS.FB_SHARED] || {};
    const allItems = await fetchAllBloggerPosts(statusQuery, true, 10);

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
    if (!Array.isArray(a.urls) || !a.urls.length) {
      throw new Error("Provide a non-empty array of URLs in 'urls'.");
    }
    const cfg = await getConfig();
    const activeItems = await fetchAllBloggerPosts("status=LIVE&status=SCHEDULED", false, 15);
    const activeByPath = new Map();
    for (const p of activeItems) {
      if (p.url) {
        const { path } = normalizeBlogUrl(p.url);
        activeByPath.set(path, {
          post_id: String(p.id || ""),
          title: p.title || "",
          status: p.status || "",
          published: p.published || "",
          url: p.url,
        });
      }
    }

    const results = [];
    for (const rawU of a.urls) {
      if (typeof rawU !== "string" || !rawU.trim()) continue;
      const { cleanUrl, host, path } = normalizeBlogUrl(rawU);
      const isOwn = cfg.blog_domains.some((d) => host === d || host.endsWith("." + d));
      if (!isOwn) {
        results.push({ input_url: rawU, action: "KEEP_NON_BLOGGER", reason: "External or non-blog URL (do not delete)." });
        continue;
      }
      if (path === "/" || path.startsWith("/p/") || path.startsWith("/search")) {
        results.push({ input_url: rawU, action: "KEEP_STATIC_OR_HOME", reason: "Blog homepage or static page (do not delete)." });
        continue;
      }
      if (activeByPath.has(path)) {
        const match = activeByPath.get(path);
        results.push({
          input_url: rawU,
          action: "KEEP_ACTIVE_BLOGGER",
          post_id: match.post_id,
          title: match.title,
          status: match.status,
          reason: "Post is active on Blogger (safe to record via mark_fb_shared).",
        });
        continue;
      }

      try {
        const resp = await fetch(cleanUrl, { headers: { "User-Agent": `msa-blogger-mcp-antigem/${VERSION}` } });
        const body = await resp.text();
        const isDead = resp.status === 404 || resp.status === 410 || body.includes("Sorry, the page you were looking for in this blog does not exist");
        if (isDead) {
          results.push({
            input_url: rawU,
            clean_url: cleanUrl,
            http_status: resp.status,
            action: "DELETE_DEAD_BLOGGER_POST",
            reason: "Post no longer exists on Blogger (HTTP 404/410).",
          });
        } else {
          results.push({
            input_url: rawU,
            clean_url: cleanUrl,
            http_status: resp.status,
            action: "REVIEW_MANUALLY",
            reason: "Not in active Blogger posts, but URL did not return 404; review before deleting.",
          });
        }
      } catch (err) {
        results.push({
          input_url: rawU,
          action: "REVIEW_MANUALLY",
          reason: `Verification failed (${err.message}); do not delete automatically.`,
        });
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
    const resp = await fetch(imageUrl, { headers: { "User-Agent": `msa-blogger-mcp-antigem/${VERSION}` } });
    if (!resp.ok) throw new Error(`Image download failed (${resp.status})`);
    const ctype = (resp.headers.get("content-type") || "").toLowerCase();
    const rawBytes = new Uint8Array(await resp.arrayBuffer());
    const textProbe = bytesToUtf8(rawBytes.subarray(0, 64)).trimStart();
    if (ctype.includes("svg") || imageUrl.split("?")[0].toLowerCase().endsWith(".svg") || textProbe.startsWith("<svg")) {
      throw new Error("Image is in SVG format. Social platforms require raster JPG/PNG/WebP images.");
    }

    let name = (typeof a.filename === "string" && a.filename.trim())
      ? a.filename.trim()
      : (new URL(imageUrl).pathname.split("/").pop() || "fb_cover.jpg");
    name = name.replace(/[^a-zA-Z0-9._-]/g, "-");
    if (!/\.(jpg|jpeg|png|webp)$/i.test(name)) {
      name += ctype.includes("png") ? ".png" : (ctype.includes("webp") ? ".webp" : ".jpg");
    }
    const cleanBytes = stripImageMetadata(rawBytes);
    const destDir = (typeof a.dest_dir === "string" && a.dest_dir.trim())
      ? a.dest_dir.trim().replace(/\/+$/, "")
      : "~/.msa-blogger-mcp/fb_tmp";
    const destPath = `${destDir}/${nowStamp(true)}_${name}`;
    const saved = await chrome.antigem.writeFile({
      path: destPath,
      data: bytesToBase64(cleanBytes),
      encoding: "base64",
    });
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
