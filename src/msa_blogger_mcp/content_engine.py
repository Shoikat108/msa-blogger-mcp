"""Smart Markdown-to-Blogger-HTML pipeline, HTML sanitizer, HTML-to-Markdown exporter & SEO linter."""

import html
import math
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Set, Tuple

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

# Tags whose entire subtree (including inner text/code) must be dropped completely
DROP_CONTENT_TAGS = {
    "script", "iframe", "object", "embed", "applet", "form", "input", "button",
    "textarea", "select", "option", "meta", "base", "link", "frame", "frameset",
    "noscript", "template", "noembed", "noframes", "foreignobject",
    "animate", "animatetransform", "animatemotion", "set", "handler", "listener", "metadata",
}

ALLOWED_HTML_TAGS = {
    "a", "abbr", "article", "aside", "b", "blockquote", "br", "caption", "cite",
    "code", "col", "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt",
    "em", "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "nav", "ol",
    "p", "pre", "q", "s", "samp", "section", "small", "span", "strong", "style",
    "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead",
    "time", "tr", "u", "ul", "var", "wbr",
}

ALLOWED_SVG_TAGS = {
    "svg", "g", "defs", "lineargradient", "radialgradient", "stop", "rect",
    "circle", "ellipse", "line", "polyline", "polygon", "path", "text", "tspan",
    "title", "desc", "clippath", "mask", "pattern", "marker", "symbol", "use",
}

ALLOWED_ALL_TAGS = ALLOWED_HTML_TAGS | ALLOWED_SVG_TAGS

GLOBAL_ALLOWED_ATTRS = {
    "id", "class", "title", "lang", "dir", "style", "role",
    "aria-label", "aria-labelledby", "aria-describedby", "aria-hidden", "tabindex",
}

TAG_ALLOWED_ATTRS: Dict[str, Set[str]] = {
    "a": {"href", "target", "rel"},
    "img": {"src", "alt", "width", "height", "loading", "decoding", "srcset", "sizes"},
    "table": {"border", "cellpadding", "cellspacing", "width", "align"},
    "td": {"colspan", "rowspan", "scope", "headers", "align", "valign", "width"},
    "th": {"colspan", "rowspan", "scope", "headers", "align", "valign", "width"},
    "col": {"span", "width"},
    "colgroup": {"span", "width"},
    "ol": {"start", "type", "reversed"},
    "details": {"open"},
    "time": {"datetime"},
    "blockquote": {"cite"},
    "q": {"cite"},
}

SVG_ALLOWED_ATTRS = {
    "id", "class", "xmlns", "viewbox", "width", "height", "x", "y", "x1", "y1",
    "x2", "y2", "cx", "cy", "r", "rx", "ry", "dx", "dy", "d", "points",
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-opacity",
    "opacity", "transform", "font-family", "font-size", "font-weight", "font-style",
    "text-anchor", "dominant-baseline", "letter-spacing", "offset", "stop-color",
    "stop-opacity", "gradientunits", "gradienttransform", "clip-path", "mask",
    "marker-start", "marker-mid", "marker-end", "preserveaspectratio",
    "role", "aria-label", "aria-hidden", "style", "href", "xlink:href",
}

_SAFE_RASTER_DATA_RE = re.compile(r"^data:image/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=\s]+$", re.IGNORECASE)
_UNSAFE_CSS_RE = re.compile(
    r"(?:expression\s*\(|javascript\s*:|vbscript\s*:|@import\b|behavior\s*:|-moz-binding\s*:|url\s*\(\s*['\"]?\s*(?:javascript|vbscript|data\s*:\s*(?:text/html|image/svg)))",
    re.IGNORECASE,
)

GLOBAL_THEME_CLASH_SELECTORS = {
    "html", "body", "*", "p", "li", "ul", "ol", "a", "img", "table",
    "tr", "td", "th", "blockquote", "pre", "code", "h1", "h2", "h3",
    "h4", "h5", "h6", "div", "span", "section", "article", "header", "footer", "nav",
}


def slugify_heading(text: str, seen: Dict[str, int]) -> str:
    """Create a deterministic, Blogger-safe heading ID slug for TOC anchor links."""
    plain = re.sub(r"<[^>]+>", "", text)
    plain = html.unescape(plain).strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "section"
    count = seen.get(slug, 0)
    seen[slug] = count + 1
    return slug if count == 0 else f"{slug}-{count + 1}"


def _is_safe_url(url: str, allow_data_image: bool = False, fragment_only: bool = False) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    # Decode control characters / entities that attackers use to obfuscate schemes like java&#x09;script:
    decoded = html.unescape(raw)
    cleaned = re.sub(r"[\s\x00-\x1f]+", "", decoded).lower()
    if not cleaned:
        return False
    if fragment_only:
        return cleaned.startswith("#") and len(cleaned) > 1
    if allow_data_image and _SAFE_RASTER_DATA_RE.match(decoded.strip()):
        return True
    if cleaned.startswith(("https://", "http://", "mailto:", "#", "/")):
        # Reject protocol-relative //evil.com if desired? Keep /path only (not //)
        if cleaned.startswith("//"):
            return False
        return True
    return False


def _sanitize_css_text(css_text: str) -> str:
    """Remove dangerous CSS constructs (@import, expression(), javascript:, vbscript:, unsafe url()) from <style>."""
    out = re.sub(r"@import\b[^;]*;?", "", css_text or "", flags=re.IGNORECASE)
    out = re.sub(r"expression\s*\([^)]*\)", "", out, flags=re.IGNORECASE)
    out = re.sub(r"(?:javascript|vbscript)\s*:", "", out, flags=re.IGNORECASE)
    out = re.sub(r"(?:behavior|-moz-binding)\s*:[^;{}]*;?", "", out, flags=re.IGNORECASE)
    out = re.sub(r"url\s*\(\s*['\"]?\s*(?:javascript|vbscript|data\s*:\s*(?:text/html|image/svg))[^)]*\)", "", out, flags=re.IGNORECASE)
    return out


class _BloggerHTMLSanitizer(HTMLParser):
    """
    Strict allowlist-based HTML & inline-SVG sanitizer for Blogger:
    - Allows only safe Blogger formatting tags/attributes and static SVG geometry tags.
    - Strips <script>, <iframe>, <object>, <embed>, active SVG elements (<animate*>, <set>, <foreignObject>),
      all on* event handlers, unsafe URL schemes (javascript:/vbscript:/data:text/html/data:image/svg+xml),
      and closes unclosed tags.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.out: List[str] = []
        self.open_stack: List[str] = []
        self.skip_depth = 0
        self.skip_tag: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if self.skip_depth > 0:
            if t == self.skip_tag and t not in VOID_TAGS:
                self.skip_depth += 1
            return

        if t in DROP_CONTENT_TAGS:
            if t not in VOID_TAGS:
                self.skip_depth = 1
                self.skip_tag = t
            return

        if t not in ALLOWED_ALL_TAGS:
            # Unknown / disallowed tag: drop the tag wrapper safely
            return

        clean_attrs = self._clean_attrs(t, attrs)
        attr_str = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in clean_attrs)
        if t in VOID_TAGS:
            self.out.append(f"<{t}{attr_str} />")
        else:
            self.out.append(f"<{t}{attr_str}>")
            self.open_stack.append(t)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if self.skip_depth > 0 or t in DROP_CONTENT_TAGS or t not in ALLOWED_ALL_TAGS:
            return
        clean_attrs = self._clean_attrs(t, attrs)
        attr_str = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in clean_attrs)
        if t in VOID_TAGS:
            self.out.append(f"<{t}{attr_str} />")
        else:
            self.out.append(f"<{t}{attr_str} />" if t in ALLOWED_SVG_TAGS else f"<{t}{attr_str}></{t}>")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self.skip_depth > 0:
            if t == self.skip_tag:
                self.skip_depth -= 1
                if self.skip_depth == 0:
                    self.skip_tag = None
            return
        if t in VOID_TAGS or t in DROP_CONTENT_TAGS or t not in ALLOWED_ALL_TAGS:
            return
        if t in self.open_stack:
            while self.open_stack:
                top = self.open_stack.pop()
                self.out.append(f"</{top}>")
                if top == t:
                    break

    def handle_data(self, data: str) -> None:
        if self.skip_depth == 0:
            if self.open_stack and self.open_stack[-1] == "style":
                self.out.append(_sanitize_css_text(data))
            else:
                self.out.append(data)

    def handle_entityref(self, name: str) -> None:
        if self.skip_depth == 0:
            self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self.skip_depth == 0:
            self.out.append(f"&#{name};")

    def _clean_attrs(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> List[Tuple[str, str]]:
        in_svg = tag in ALLOWED_SVG_TAGS
        allowed = SVG_ALLOWED_ATTRS if in_svg else (GLOBAL_ALLOWED_ATTRS | TAG_ALLOWED_ATTRS.get(tag, set()))
        cleaned: List[Tuple[str, str]] = []
        for k, v in attrs:
            if not k:
                continue
            kl = k.lower().strip()
            val = "" if v is None else v
            if kl.startswith("on"):
                continue
            if kl not in allowed:
                continue
            if kl in ("href", "xlink:href"):
                if in_svg:
                    if not _is_safe_url(val, allow_data_image=False, fragment_only=True):
                        continue
                else:
                    if not _is_safe_url(val, allow_data_image=False):
                        continue
            elif kl == "src":
                if not _is_safe_url(val, allow_data_image=(tag == "img")):
                    continue
            elif kl == "style":
                if _UNSAFE_CSS_RE.search(val):
                    continue
            elif kl == "target":
                if val.strip().lower() not in ("_blank", "_self"):
                    continue
            cleaned.append((kl, val))
        return cleaned

    def get_html(self) -> str:
        while self.open_stack:
            self.out.append(f"</{self.open_stack.pop()}>")
        return "".join(self.out)


def sanitize_blogger_html(raw_html: str) -> str:
    """Apply strict allowlist sanitization while preserving clean Blogger HTML, scoped CSS & static SVG."""
    sanitizer = _BloggerHTMLSanitizer()
    sanitizer.feed(raw_html or "")
    sanitizer.close()
    return sanitizer.get_html().strip()


def sanitize_svg_xml(svg_text: str) -> str:
    """
    Parse and strictly allowlist-sanitize standalone SVG XML:
    - Rejects DOCTYPE/ENTITY declarations (XXE defense).
    - Removes XML comments, <metadata>, <script>, <foreignObject>, <animate*>, <set>, all on* handlers,
      and any non-internal href/xlink:href attributes.
    - Guarantees xmlns="http://www.w3.org/2000/svg".
    """
    raw = (svg_text or "").strip()
    if not raw:
        raise ValueError("SVG markup cannot be empty.")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", raw, re.IGNORECASE):
        raise ValueError("SVG containing DOCTYPE or ENTITY declarations is not allowed.")

    # Strip comments before XML parsing
    raw = re.sub(r"<!--.*?-->", "", raw, flags=re.DOTALL).strip()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as err:
        raise ValueError(f"Invalid SVG XML markup: {err}") from err

    def _local(tag_or_attr: str) -> str:
        return tag_or_attr.split("}", 1)[-1]

    if _local(root.tag).lower() != "svg":
        raise ValueError("Root XML element must be <svg>.")

    def _clean_elem(elem: ET.Element) -> ET.Element:
        local_name = _local(elem.tag)
        new_el = ET.Element(local_name)
        if elem.text is not None:
            new_el.text = elem.text
        if elem.tail is not None:
            new_el.tail = elem.tail

        for attr_k, attr_v in elem.attrib.items():
            # Normalize namespace-prefixed xlink:href
            if "xlink" in attr_k.lower() and _local(attr_k).lower() == "href":
                norm_k = "href"
            else:
                norm_k = _local(attr_k)
            kl = norm_k.lower()
            if kl.startswith("on") or kl not in SVG_ALLOWED_ATTRS:
                continue
            if kl in ("href", "xlink:href") and not _is_safe_url(attr_v, fragment_only=True):
                continue
            if kl == "style" and _UNSAFE_CSS_RE.search(attr_v):
                continue
            new_el.set(norm_k, attr_v)

        for child in list(elem):
            child_local = _local(child.tag).lower()
            if child_local in DROP_CONTENT_TAGS or child_local not in ALLOWED_SVG_TAGS:
                continue
            new_el.append(_clean_elem(child))
        return new_el

    cleaned_root = _clean_elem(root)
    cleaned_root.set("xmlns", "http://www.w3.org/2000/svg")
    return ET.tostring(cleaned_root, encoding="unicode").strip()


def _render_inline_md(text: str) -> str:
    """Convert inline Markdown (code spans, images, links, bold, italic, strikethrough) safely."""
    code_tokens: Dict[str, str] = {}

    def _save_code(m: re.Match) -> str:
        key = f"\x00CODE{len(code_tokens)}\x00"
        code_tokens[key] = f"<code>{html.escape(m.group(1), quote=False)}</code>"
        return key

    work = re.sub(r"`([^`]+)`", _save_code, text)

    # Strip raw <script> / <iframe> tags outside inline backtick code spans
    work = re.sub(r"<(script|iframe)\b[^>]*>.*?</\1>", "", work, flags=re.DOTALL | re.IGNORECASE)

    # Escape raw HTML angle brackets except intentional inline tags before sanitization
    work = html.escape(work, quote=False)

    # Images: ![alt](url "optional title")
    def _repl_img(m: re.Match) -> str:
        alt_txt = html.escape(html.unescape(m.group(1)), quote=True)
        raw_target = html.unescape(m.group(2)).strip()
        title_attr = ""
        tm = re.match(r'^(\S+)\s+["\'](.+)["\']$', raw_target)
        if tm:
            url, title = tm.group(1), tm.group(2)
            title_attr = f' title="{html.escape(title, quote=True)}"'
        else:
            url = raw_target
        if not _is_safe_url(url, allow_data_image=True):
            return ""
        return f'<img src="{html.escape(url, quote=True)}" alt="{alt_txt}"{title_attr} loading="lazy" style="max-width:100%;height:auto;" />'

    work = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _repl_img, work)

    # Links: [label](url "optional title")
    def _repl_link(m: re.Match) -> str:
        label = m.group(1)
        raw_target = html.unescape(m.group(2)).strip()
        title_attr = ""
        tm = re.match(r'^(\S+)\s+["\'](.+)["\']$', raw_target)
        if tm:
            url, title = tm.group(1), tm.group(2)
            title_attr = f' title="{html.escape(title, quote=True)}"'
        else:
            url = raw_target
        if not _is_safe_url(url):
            return label
        return f'<a href="{html.escape(url, quote=True)}"{title_attr}>{label}</a>'

    work = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _repl_link, work)

    # Bold, Italic, Strikethrough
    work = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", work)
    work = re.sub(r"__(.+?)__", r"<strong>\1</strong>", work)
    work = re.sub(r"~~(.+?)~~", r"<del>\1</del>", work)
    work = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", work)
    work = re.sub(r"(?<![A-Za-z0-9_])_([^_]+)_(?![A-Za-z0-9_])", r"<em>\1</em>", work)

    for key, val in code_tokens.items():
        work = work.replace(key, val)
    return work


def _split_table_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", s)]


def _is_table_divider(line: str) -> bool:
    s = line.strip()
    if "|" not in s:
        return False
    cells = _split_table_row(s)
    return bool(cells) and all(bool(re.match(r"^:?-{3,}:?$", c)) for c in cells)


def markdown_to_blogger_html(markdown_text: str, sanitize: bool = True) -> str:
    """
    Convert Markdown into clean, semantic, Blogger-safe HTML:
    - Headings receive deterministic IDs for TOC anchor links (H1 auto-demoted to H2 optional? Kept semantic with IDs).
    - Tables are wrapped in responsive horizontal scroll containers.
    - Fenced code blocks are HTML-escaped cleanly.
    - Output passes through Blogger HTML sanitization to strip unsafe scripts/broken tags.
    """
    raw_input = markdown_text or ""
    lines = raw_input.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: List[str] = []
    heading_seen: Dict[str, int] = {}
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 1. Fenced code block (``` or ~~~)
        fence_m = re.match(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)\s*$", stripped)
        if fence_m:
            fence_marker = fence_m.group(1)[0] * len(fence_m.group(1))
            lang = fence_m.group(2).strip()
            code_lines: List[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith(fence_marker):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            escaped_code = html.escape("\n".join(code_lines), quote=False)
            cls = f' class="language-{html.escape(lang, quote=True)}"' if lang else ""
            blocks.append(
                f'<pre style="overflow-x:auto;padding:14px;border-radius:8px;"><code{cls}>{escaped_code}</code></pre>'
            )
            continue

        # 2. Horizontal Rule
        if re.match(r"^(?:-\s*){3,}$|^(?:\*\s*){3,}$|^(?:_\s*){3,}$", stripped):
            blocks.append("<hr />")
            i += 1
            continue

        # 3. ATX Heading (# .. ######)
        hm = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", stripped)
        if hm:
            level = len(hm.group(1))
            raw_title = hm.group(2)
            rendered = _render_inline_md(raw_title)
            hid = slugify_heading(rendered, heading_seen)
            blocks.append(f'<h{level} id="{hid}">{rendered}</h{level}>')
            i += 1
            continue

        # 4. Pipe Table
        if "|" in stripped and i + 1 < n and _is_table_divider(lines[i + 1]):
            headers = _split_table_row(stripped)
            aligns_raw = _split_table_row(lines[i + 1])
            aligns: List[str] = []
            for a in aligns_raw:
                if a.startswith(":") and a.endswith(":"):
                    aligns.append("center")
                elif a.endswith(":"):
                    aligns.append("right")
                elif a.startswith(":"):
                    aligns.append("left")
                else:
                    aligns.append("")
            i += 2
            body_rows: List[List[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                body_rows.append(_split_table_row(lines[i]))
                i += 1

            th_cells = []
            for idx, h_cell in enumerate(headers):
                al = aligns[idx] if idx < len(aligns) else ""
                st = f' style="text-align:{al};"' if al else ""
                th_cells.append(f"<th{st}>{_render_inline_md(h_cell)}</th>")
            thead = f"<thead><tr>{''.join(th_cells)}</tr></thead>"

            tr_list = []
            for row in body_rows:
                td_cells = []
                for idx in range(len(headers)):
                    cell_val = row[idx] if idx < len(row) else ""
                    al = aligns[idx] if idx < len(aligns) else ""
                    st = f' style="text-align:{al};"' if al else ""
                    td_cells.append(f"<td{st}>{_render_inline_md(cell_val)}</td>")
                tr_list.append(f"<tr>{''.join(td_cells)}</tr>")
            tbody = f"<tbody>{''.join(tr_list)}</tbody>" if tr_list else ""
            blocks.append(
                '<div class="msa-table-scroll" style="overflow-x:auto;max-width:100%;margin:16px 0;">'
                f'<table style="width:100%;border-collapse:collapse;">{thead}{tbody}</table>'
                "</div>"
            )
            continue

        # 5. Blockquote
        if stripped.startswith(">"):
            q_lines: List[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            inner = markdown_to_blogger_html("\n".join(q_lines), sanitize=False)
            blocks.append(f"<blockquote>{inner}</blockquote>")
            continue

        # 6. Unordered List
        if re.match(r"^[-*+]\s+", stripped):
            items: List[str] = []
            while i < n and re.match(r"^\s*[-*+]\s+", lines[i]):
                item_txt = re.sub(r"^\s*[-*+]\s+", "", lines[i]).strip()
                # Task list checkbox support
                if item_txt.startswith("[x] ") or item_txt.startswith("[X] "):
                    items.append(f"<li>&#9745; {_render_inline_md(item_txt[4:])}</li>")
                elif item_txt.startswith("[ ] "):
                    items.append(f"<li>&#9744; {_render_inline_md(item_txt[4:])}</li>")
                else:
                    items.append(f"<li>{_render_inline_md(item_txt)}</li>")
                i += 1
            blocks.append(f"<ul>{''.join(items)}</ul>")
            continue

        # 7. Ordered List
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < n and re.match(r"^\s*\d+\.\s+", lines[i]):
                item_txt = re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip()
                items.append(f"<li>{_render_inline_md(item_txt)}</li>")
                i += 1
            blocks.append(f"<ol>{''.join(items)}</ol>")
            continue

        # 8. Pass-through raw HTML block (sanitized downstream by sanitize_blogger_html)
        if re.match(r"^<(?:div|section|figure|table|aside|nav|style|details|blockquote|script|iframe)\b", stripped, re.IGNORECASE):
            raw_lines = [line]
            i += 1
            while i < n and lines[i].strip():
                raw_lines.append(lines[i])
                i += 1
            blocks.append("\n".join(raw_lines))
            continue

        # 9. Paragraph
        p_lines = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or re.match(r"^(#{1,6}\s+|`{3,}|~{3,}|>\s?|[-*+]\s+|\d+\.\s+|(?:-\s*){3,}$)", nxt)
                or ("|" in nxt and i + 1 < n and _is_table_divider(lines[i + 1]))
            ):
                break
            p_lines.append(nxt)
            i += 1
        blocks.append(f"<p>{_render_inline_md(' '.join(p_lines))}</p>")

    joined = "\n\n".join(blocks)
    return sanitize_blogger_html(joined) if sanitize else joined


def html_to_markdown(raw_html: str) -> str:
    """Convert Blogger post HTML into clean, portable Markdown for local export/backup."""
    s = raw_html or ""
    s = re.sub(r"<(style|script)\b[^>]*>.*?</\1>", "", s, flags=re.DOTALL | re.IGNORECASE)

    # Preserve <pre><code>...</code></pre> blocks first
    pre_tokens: Dict[str, str] = {}

    def _save_pre(m: re.Match) -> str:
        inner = m.group(1)
        lang_m = re.search(r'class=["\'][^"\']*language-([A-Za-z0-9_+-]+)', inner)
        lang = lang_m.group(1) if lang_m else ""
        code_txt = re.sub(r"<[^>]+>", "", inner)
        code_txt = html.unescape(code_txt).strip("\n")
        key = f"__MDPRE_{len(pre_tokens)}__"
        pre_tokens[key] = f"\n\n```{lang}\n{code_txt}\n```\n\n"
        return key

    s = re.sub(r"<pre\b[^>]*>(.*?)</pre>", _save_pre, s, flags=re.DOTALL | re.IGNORECASE)

    # Tables -> Markdown pipe tables
    def _conv_table(m: re.Match) -> str:
        tbl = m.group(0)
        rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", tbl, flags=re.DOTALL | re.IGNORECASE)
        md_rows: List[List[str]] = []
        for r in rows:
            cells = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", r, flags=re.DOTALL | re.IGNORECASE)
            clean_cells = [
                html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c))).strip().replace("|", "\\|")
                for c in cells
            ]
            if clean_cells:
                md_rows.append(clean_cells)
        if not md_rows:
            return ""
        cols = max(len(r) for r in md_rows)
        norm_rows = [r + [""] * (cols - len(r)) for r in md_rows]
        header = "| " + " | ".join(norm_rows[0]) + " |"
        divider = "| " + " | ".join(["---"] * cols) + " |"
        body = ["| " + " | ".join(r) + " |" for r in norm_rows[1:]]
        return "\n\n" + "\n".join([header, divider, *body]) + "\n\n"

    s = re.sub(r"<table\b[^>]*>.*?</table>", _conv_table, s, flags=re.DOTALL | re.IGNORECASE)

    # Headings
    for lvl in range(1, 7):
        hashes = "#" * lvl
        s = re.sub(
            rf"<h{lvl}\b[^>]*>(.*?)</h{lvl}>",
            lambda m, h=hashes: f"\n\n{h} {re.sub(r'<[^>]+>', '', m.group(1)).strip()}\n\n",
            s,
            flags=re.DOTALL | re.IGNORECASE,
        )

    # Images & Links
    def _conv_img(m: re.Match) -> str:
        tag = m.group(0)
        src_m = re.search(r'src=["\']([^"\']+)["\']', tag, re.IGNORECASE)
        alt_m = re.search(r'alt=["\']([^"\']*)["\']', tag, re.IGNORECASE)
        if not src_m:
            return ""
        return f"\n\n![{html.unescape(alt_m.group(1)) if alt_m else ''}]({html.unescape(src_m.group(1))})\n\n"

    s = re.sub(r"<img\b[^>]*>", _conv_img, s, flags=re.IGNORECASE)

    def _conv_a(m: re.Match) -> str:
        href, inner = m.group(1), m.group(2)
        txt = re.sub(r"<[^>]+>", "", inner).strip() or href
        return f"[{txt}]({html.unescape(href)})"

    s = re.sub(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', _conv_a, s, flags=re.DOTALL | re.IGNORECASE)

    # Inline formatting
    s = re.sub(r"<(?:strong|b)\b[^>]*>(.*?)</(?:strong|b)>", r"**\1**", s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"<(?:em|i)\b[^>]*>(.*?)</(?:em|i)>", r"*\1*", s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"<code\b[^>]*>(.*?)</code>", lambda m: f"`{html.unescape(re.sub(r'<[^>]+>', '', m.group(1)))}`", s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"<hr\b[^>]*/?>", "\n\n---\n\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<br\b[^>]*/?>", "\n", s, flags=re.IGNORECASE)

    # Lists & Blockquotes
    def _clean_li(raw_item: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_item)).strip()

    def _conv_ul(m: re.Match) -> str:
        items = re.findall(r"<li\b[^>]*>(.*?)</li>", m.group(1), flags=re.DOTALL | re.IGNORECASE)
        lines_out = [f"- {_clean_li(it)}" for it in items]
        return "\n\n" + "\n".join(lines_out) + "\n\n"

    def _conv_ol(m: re.Match) -> str:
        items = re.findall(r"<li\b[^>]*>(.*?)</li>", m.group(1), flags=re.DOTALL | re.IGNORECASE)
        lines_out = [f"{idx}. {_clean_li(it)}" for idx, it in enumerate(items, 1)]
        return "\n\n" + "\n".join(lines_out) + "\n\n"

    s = re.sub(r"<ul\b[^>]*>(.*?)</ul>", _conv_ul, s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(r"<ol\b[^>]*>(.*?)</ol>", _conv_ol, s, flags=re.DOTALL | re.IGNORECASE)
    s = re.sub(
        r"<blockquote\b[^>]*>(.*?)</blockquote>",
        lambda m: "\n\n> " + re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1))).strip() + "\n\n",
        s,
        flags=re.DOTALL | re.IGNORECASE,
    )

    # Paragraphs and remaining containers
    s = re.sub(r"</(?:p|div|section|figure|figcaption|aside|nav)>", "\n\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)

    for key, val in pre_tokens.items():
        s = s.replace(key, val)

    # Normalize excessive blank lines
    lines_clean = [ln.rstrip() for ln in s.splitlines()]
    compact = re.sub(r"\n{3,}", "\n\n", "\n".join(lines_clean)).strip()
    return compact + "\n"


def _detect_unscoped_css_selectors(raw_html: str) -> List[str]:
    """Find unscoped global CSS selectors inside <style> blocks that risk clashing with Blogger themes."""
    style_blocks = re.findall(r"<style\b[^>]*>(.*?)</style>", raw_html or "", flags=re.DOTALL | re.IGNORECASE)
    unscoped: List[str] = []
    for block in style_blocks:
        no_comments = re.sub(r"/\*.*?\*/", "", block, flags=re.DOTALL)
        # Strip @media / @keyframes wrapper headers while inspecting inner rules
        flat = re.sub(r"@media[^{]+\{", "", no_comments, flags=re.IGNORECASE)
        for rule_m in re.finditer(r"([^{}@]+)\{[^{}]*\}", flat):
            sel_group = rule_m.group(1).strip()
            if not sel_group or sel_group.startswith(("@", "from", "to")) or re.match(r"^\d+%$", sel_group):
                continue
            for single in sel_group.split(","):
                s = single.strip()
                if not s:
                    continue
                # If the selector has a class (.) or ID (#) scope prefix, it is safely scoped
                first_token = re.split(r"[\s>+~]+", s)[0]
                base_elem = re.split(r"[:\[]", first_token)[0].strip().lower()
                if "." not in first_token and "#" not in first_token and base_elem in GLOBAL_THEME_CLASH_SELECTORS:
                    if s not in unscoped:
                        unscoped.append(s)
    return unscoped


def audit_post_html_content(raw_html: str, title: str = "", custom_meta_data: str = "") -> Dict[str, Any]:
    """
    Pre-publish SEO & Blogger formatting linter:
    - Heading hierarchy (warns on H1 inside body or skipped heading levels like H2 -> H4)
    - Missing/empty alt attributes on <img> tags
    - Unsecured http:// links and empty <a> anchor tags
    - Word count, estimated reading time, and suggested meta summary length (140-150 chars)
    - Inline <style> unscoped global selector conflict risks
    """
    content = raw_html or ""
    warnings: List[Dict[str, Any]] = []

    # 1. Heading hierarchy check
    headings = [
        (int(m.group(1)), html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip())
        for m in re.finditer(r"<h([1-6])\b[^>]*>(.*?)</h\1>", content, flags=re.DOTALL | re.IGNORECASE)
    ]
    h1_count = sum(1 for lvl, _ in headings if lvl == 1)
    if h1_count > 1:
        warnings.append({
            "rule": "multiple_h1",
            "severity": "high",
            "message": f"Found {h1_count} <h1> tags in post body. Blogger already renders the post title as <h1>; use <h2> for main sections.",
        })
    elif h1_count == 1:
        warnings.append({
            "rule": "body_h1_duplicate",
            "severity": "medium",
            "message": "Found an <h1> tag inside post body. Blogger themes render the post title as <h1>; prefer starting body headings at <h2>.",
        })

    prev_lvl: Optional[int] = None
    for lvl, h_txt in headings:
        if prev_lvl is not None and lvl > prev_lvl + 1:
            warnings.append({
                "rule": "skipped_heading_level",
                "severity": "medium",
                "message": f"Skipped heading level from <h{prev_lvl}> to <h{lvl}> ('{h_txt[:60]}'). Keep hierarchy sequential.",
            })
        prev_lvl = lvl

    # 2. Missing alt attributes on <img>
    imgs = re.findall(r"<img\b[^>]*>", content, flags=re.IGNORECASE)
    missing_alt_srcs: List[str] = []
    http_img_srcs: List[str] = []
    for img_tag in imgs:
        src_m = re.search(r'src=["\']([^"\']*)["\']', img_tag, re.IGNORECASE)
        src_val = src_m.group(1) if src_m else "(unknown)"
        alt_m = re.search(r'\balt=["\']([^"\']*)["\']', img_tag, re.IGNORECASE)
        if not alt_m or not alt_m.group(1).strip():
            missing_alt_srcs.append(src_val[:100])
        if src_val.lower().startswith("http://"):
            http_img_srcs.append(src_val[:100])

    if missing_alt_srcs:
        warnings.append({
            "rule": "missing_img_alt",
            "severity": "high",
            "count": len(missing_alt_srcs),
            "examples": missing_alt_srcs[:5],
            "message": f"{len(missing_alt_srcs)} <img> tag(s) have missing or empty alt attributes.",
        })
    if http_img_srcs:
        warnings.append({
            "rule": "insecure_http_image",
            "severity": "high",
            "count": len(http_img_srcs),
            "examples": http_img_srcs[:5],
            "message": f"{len(http_img_srcs)} image(s) use insecure http:// URLs (causes mixed-content warnings on HTTPS blogs).",
        })

    # 3. Unsecured http:// links and empty anchor tags
    http_links: List[str] = []
    empty_anchors = 0
    for am in re.finditer(r"<a\b([^>]*)>(.*?)</a>", content, flags=re.DOTALL | re.IGNORECASE):
        attrs_raw, inner_html = am.group(1), am.group(2)
        href_m = re.search(r'href=["\']([^"\']*)["\']', attrs_raw, re.IGNORECASE)
        href_val = href_m.group(1).strip() if href_m else ""
        inner_text = html.unescape(re.sub(r"<[^>]+>", "", inner_html)).strip()
        has_img_or_aria = ("<img" in inner_html.lower()) or bool(re.search(r"aria-label=", attrs_raw, re.IGNORECASE))

        if not href_val or (not inner_text and not has_img_or_aria):
            empty_anchors += 1
        elif href_val.lower().startswith("http://"):
            http_links.append(href_val[:100])

    if http_links:
        warnings.append({
            "rule": "insecure_http_link",
            "severity": "medium",
            "count": len(http_links),
            "examples": http_links[:5],
            "message": f"{len(http_links)} anchor link(s) use unsecured http:// instead of https://.",
        })
    if empty_anchors:
        warnings.append({
            "rule": "empty_anchor_tag",
            "severity": "medium",
            "count": empty_anchors,
            "message": f"{empty_anchors} <a> tag(s) have an empty href or no accessible anchor text.",
        })

    # 4. Inline <style> theme conflict risk check
    unscoped_selectors = _detect_unscoped_css_selectors(content)
    if unscoped_selectors:
        warnings.append({
            "rule": "unscoped_inline_style",
            "severity": "high",
            "selectors": unscoped_selectors[:8],
            "message": (
                f"Inline <style> defines unscoped global selector(s): {', '.join(unscoped_selectors[:6])}. "
                "Prefix all post styles with a unique wrapper class (e.g. '.my-post-wrap p') so they do not break your Blogger theme."
            ),
        })

    # 5. Word count, reading time & meta summary suggestion
    prose = re.sub(r"<(style|script)\b[^>]*>.*?</\1>", " ", content, flags=re.DOTALL | re.IGNORECASE)
    prose = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", prose))).strip()
    words = prose.split() if prose else []
    word_count = len(words)
    reading_time_minutes = max(1, math.ceil(word_count / 200)) if word_count > 0 else 0

    suggested_summary = prose[:147].rsplit(" ", 1)[0].rstrip(".,;:") + "." if len(prose) > 150 else prose
    meta_len = len(custom_meta_data.strip()) if custom_meta_data else 0
    if custom_meta_data:
        if meta_len > 150:
            warnings.append({
                "rule": "meta_summary_too_long",
                "severity": "low",
                "message": f"Search description is {meta_len} chars; Blogger truncates descriptions over 150 characters (ideal: 140-149 chars).",
            })
        elif meta_len < 100:
            warnings.append({
                "rule": "meta_summary_short",
                "severity": "low",
                "message": f"Search description is {meta_len} chars; aim for 140-149 characters to maximize SERP snippet space.",
            })

    penalty = sum(15 if w["severity"] == "high" else (8 if w["severity"] == "medium" else 3) for w in warnings)
    score = max(0, 100 - penalty)

    return {
        "title": title or None,
        "passed": len(warnings) == 0,
        "seo_health_score": score,
        "metrics": {
            "word_count": word_count,
            "estimated_reading_time_minutes": reading_time_minutes,
            "headings_count": len(headings),
            "images_count": len(imgs),
            "current_meta_description_length": meta_len if custom_meta_data else None,
            "recommended_meta_description_range": "140-149 characters (Blogger hard limit: 150)",
            "suggested_meta_summary": suggested_summary,
        },
        "warnings_count": len(warnings),
        "warnings": warnings,
    }
