"""Files uploaded to Linear in a prompt's texts (docs/specs/inputs.md R18, R20, R21, R22, D14, D15). Pure functions:
the prompts' handling (`prompts.py`) downloads each upload with Linear's client (`client.py`) and sends it to the API.

- `find` is R18: every Markdown link or image whose URL, in angle brackets or not, starts with UPLOADS, each URL once,
  in the order it first appears in the texts as given, with the link's text where it first appears, Markdown's
  backslash escapes removed (R20). A regex over the raw text, no Markdown parser: a link in a code span counts too,
  and a link with a title, a bare URL and a URL on any other host stay text. The scan is linear in the text's length,
  since it runs in the adapter's one loop (inputs D16): a `[` that opens no link is passed with its text, in which no
  `[` could open a link either; an upload URL is read to its end once, and a link that starts inside it, whose URL
  ends there too, takes that end without reading it again.
- `disposition_name` and `input_name` are R20's name (D14): the answer's `Content-Disposition` file name, its
  `filename*` before its `filename`, whatever its type (`inline` or `attachment`), else the link's text, else `file`;
  fitted to inputs R4's pattern and prefixed by the first 8 hex digits of the SHA-256 of the URL.
- `rewrite` is R21 (D15): each upload's URL in a text replaced by its input's path, nothing else changed.
- `detail` is R22's `<detail>`, with R22's four reasons."""

from __future__ import annotations

import codecs
import hashlib
import re
import string
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import unquote

UPLOADS = 'https://uploads.linear.app/'  # R18: the host of Linear's uploads, the only one downloaded from
INPUTS = 'local_state/inputs/'  # R21, D15: where a job finds an input (inputs R13)
NAME_CHARS = 91  # R20: the file name's last 91 characters, so that the name is at most 100 (inputs R4)

# R22's reasons
ANSWERED = 'the download was answered {status}'
ABOVE_FILE = 'above 20 MiB'
TOO_MANY = 'more than 20 files'
ABOVE_ALL = 'above 20 MiB in all'

# R18: a link's head, `[text](` and the upload URL's start, `<` before it in the angled form (an image's `!` before it
# changes nothing found); the text allows backslash escapes, and an unescaped `[` or `]` ends it. Every `[` matches,
# without `head` when it opens no link to an upload
_HEAD = re.compile(rf'\[(?P<text>(?:\\.|[^\\\[\]])*)(?P<head>\]\((?P<angled><)?{re.escape(UPLOADS)})?', re.DOTALL)
_URL_END = re.compile(r'[\s)>]')  # R18: an upload's URL runs to white space, `)` or `>`
_ESCAPE = re.compile('\\\\([' + re.escape(string.punctuation) + '])')  # CommonMark: a backslash before punctuation
_PARAM = re.compile(r';\s*(?P<name>[^\s=;]+)\s*=\s*(?:"(?P<quoted>(?:\\.|[^"\\])*)"|(?P<token>[^\s;]*))', re.DOTALL)
_UNSAFE = re.compile(r'[^A-Za-z0-9._-]')


@dataclass(frozen=True)
class Upload:
    """R18: an upload's URL, and its link's text where the URL first appears, unescaped (R20)."""

    url: str
    text: str


def _links(text: str) -> Iterator[tuple[str, int, int]]:
    """R18: the text's links to uploads, in order, none inside another: each its raw text and its URL's span. A head
    whose URL isn't closed (`>)` in the angled form, `)` in the other) opens no link, and the scan goes on inside its
    URL. A URL that starts inside it ends where it ends: that end is kept, so no URL is read to its end twice."""
    pos = 0
    run_end = -1  # the end of the last URL read to its end; URLs start in order, so one that starts by it is inside
    while (match := _HEAD.search(text, pos)) is not None:
        pos = match.end()
        if match.group('head') is None:
            continue
        start = pos - len(UPLOADS)
        if start > run_end:
            stop = _URL_END.search(text, pos)
            run_end = stop.start() if stop is not None else len(text)
        closer = '>)' if match.group('angled') else ')'
        if text.startswith(closer, run_end):
            yield match.group('text'), start, run_end
            pos = run_end + len(closer)


def unescape(text: str) -> str:
    """R20: a link's text without Markdown's backslash escapes (a backslash before an ASCII punctuation character)."""
    return _ESCAPE.sub(r'\1', text)


def find(*texts: str) -> list[Upload]:
    """R18: the uploads of the texts, each URL once, in the order it first appears, the texts in the order given."""
    found: dict[str, Upload] = {}
    for text in texts:
        for raw, start, end in _links(text):
            url = text[start:end]
            if url not in found:
                found[url] = Upload(url, unescape(raw))
    return list(found.values())


def _extended(value: str | None) -> str | None:
    """RFC 8187's `charset'language'percent-encoded`; one that doesn't decode counts as absent."""
    if value is None:
        return None
    charset, first, rest = value.partition("'")
    _, second, encoded = rest.partition("'")
    if not first or not second:
        return None
    try:
        codecs.lookup(charset)  # unquote decodes nothing, so checks no charset, in a value without `%`
        return unquote(encoded, encoding=charset, errors='strict') or None
    except (LookupError, UnicodeDecodeError):
        return None


def disposition_name(header: str | None) -> str | None:
    """R20: the file name of a `Content-Disposition`, its `filename*` (RFC 6266) before its `filename`, whatever its
    type; parameter names in any case. An empty value, or a `filename*` that doesn't decode, counts as absent."""
    if header is None:
        return None
    params: dict[str, str] = {}
    for match in _PARAM.finditer(header):
        quoted = match.group('quoted')
        value = re.sub(r'\\(.)', r'\1', quoted, flags=re.DOTALL) if quoted is not None else match.group('token')
        params.setdefault(match.group('name').lower(), value)
    return _extended(params.get('filename*')) or params.get('filename') or None


def input_name(upload: Upload, filename: str | None) -> str:
    """R20 (D14): the file name, else the link's text, else `file`; each character outside `A-Za-z0-9._-` replaced by
    `_`; its last 91 characters; prefixed by `<8 hex>-` of the SHA-256 of the URL."""
    fitted = _UNSAFE.sub('_', filename or upload.text or 'file')[-NAME_CHARS:]
    return f'{hashlib.sha256(upload.url.encode()).hexdigest()[:8]}-{fitted}'


def detail(upload: Upload, reason: str) -> str:
    """R22's `<detail>`: the link's text where the URL first appears, or its URL when that text is empty, and why."""
    return f'{upload.text or upload.url}: {reason}'


def rewrite(text: str, names: dict[str, str]) -> str:
    """R21 (D15): each upload's URL that `names` names replaced by `local_state/inputs/<name>`, its angle brackets and
    its link's text kept; every other character as it was."""
    parts: list[str] = []
    pos = 0
    for _, start, end in _links(text):
        name = names.get(text[start:end])
        if name is not None:
            parts += [text[pos:start], INPUTS, name]
            pos = end
    parts.append(text[pos:])
    return ''.join(parts)
