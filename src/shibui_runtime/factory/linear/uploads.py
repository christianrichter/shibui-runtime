"""Files uploaded to Linear in a prompt's texts (docs/specs/inputs.md R18, R20, R21, R22, D14, D15, D17). Pure
functions: the prompts' handling (`prompts.py`) downloads each upload with Linear's client (`client.py`) and sends it to
the API.

- `find` is R18 (D17): an upload is its URL, wherever it stands in the text: every match of `_UPLOAD`, three UUIDs on
  UPLOADS and an optional query, in a Markdown link, in a Linear tag's JSON, in a code span or bare. Neither Markdown
  nor Linear's tags are parsed. An upload's identity is its URL without its query (`Upload.url`), each once, in the
  order it first appears in the texts as given. The scan is linear in the text's length, since it runs in the
  adapter's one loop (inputs D16): an attempt that fails reads at most 137 characters (a match's URL) and the
  lookahead's two, and a query is read once, by the match that takes it.
- `disposition_name` and `input_name` are R20's name (D14): the answer's `Content-Disposition` file name, its
  `filename*` before its `filename`, whatever its type (`inline` or `attachment`), else `file`; fitted to inputs R4's
  pattern and prefixed by the first 8 hex digits of the SHA-256 of the URL without its query.
- `rewrite` is R21 (D15): each match, its query included, replaced by its input's path, looked up by its identity;
  every other character kept. A match is at least 137 characters and a path at most 119 (`local_state/inputs/` and a
  name of at most 100), so a rewrite never makes a text longer.
- `detail` is R22's `<detail>`: the URL without its query, so that no post holds a signature, with R22's four
  reasons."""

from __future__ import annotations

import codecs
import hashlib
import re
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

_UUID = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
# R18 (D17): an upload's URL, `url`, three UUIDs on UPLOADS, followed by no letter, digit, `/`, `_` or `-` and by no
# `.` before one of them; then its query, if a `?` follows, to the first white space, quote, backtick, `<`, `>`, `(`,
# `)`, `[`, `]` or backslash
_UPLOAD = re.compile(
    rf'(?P<url>{re.escape(UPLOADS)}{_UUID}/{_UUID}/{_UUID})(?![A-Za-z0-9/_-]|\.[A-Za-z0-9_-])'
    r"""(?:\?[^\s"'`<>()\[\]\\]*)?"""
)
_PARAM = re.compile(r';\s*(?P<name>[^\s=;]+)\s*=\s*(?:"(?P<quoted>(?:\\.|[^"\\])*)"|(?P<token>[^\s;]*))', re.DOTALL)
_UNSAFE = re.compile(r'[^A-Za-z0-9._-]')


@dataclass(frozen=True)
class Upload:
    """R18 (D17): an upload, by its URL without its query."""

    url: str


def find(*texts: str) -> list[Upload]:
    """R18: the uploads of the texts, each URL without its query once, in the order it first appears, the texts in the
    order given."""
    urls = dict.fromkeys(match.group('url') for text in texts for match in _UPLOAD.finditer(text))
    return [Upload(url) for url in urls]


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
    """R20 (D14): the file name, else `file`; each character outside `A-Za-z0-9._-` replaced by `_`; its last 91
    characters; prefixed by `<8 hex>-` of the SHA-256 of the URL without its query."""
    fitted = _UNSAFE.sub('_', filename or 'file')[-NAME_CHARS:]
    return f'{hashlib.sha256(upload.url.encode()).hexdigest()[:8]}-{fitted}'


def detail(upload: Upload, reason: str) -> str:
    """R22's `<detail>`: the upload's URL without its query, and why."""
    return f'{upload.url}: {reason}'


def rewrite(text: str, names: dict[str, str]) -> str:
    """R21 (D15): each upload's match whose URL without its query `names` names, the query included, replaced by
    `local_state/inputs/<name>`; every other character as it was."""

    def path(match: re.Match[str]) -> str:
        name = names.get(match.group('url'))
        return match.group() if name is None else INPUTS + name

    return _UPLOAD.sub(path, text)
