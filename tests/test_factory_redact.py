"""The worker's redactor (worker R19, D33): its text, bytes and file forms agree, and empty secrets are dropped."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from shibui_runtime.factory.redact import Redactor

A, B = 'gh-secret', 'glpat-ABCDEFGHIJKLMNOP'  # fakes
REDACTOR = Redactor((A, B))
# bytes that aren't UTF-8: an encoded surrogate, a stray lead byte, a lone continuation byte
NOT_UTF8 = b'\xed\xa0\x80\xc3\x80\xff'

CASES = {
    'at the start': (f'{A} then text', '*** then text'),
    'at the end': (f'text then {B}', 'text then ***'),
    'twice': (f'{A} and {A}', '*** and ***'),
    'two adjacent': (f'x{A}{B}y', 'x******y'),
    'none': ('nothing secret', 'nothing secret'),
}


@pytest.mark.parametrize(('given', 'expected'), CASES.values(), ids=CASES.keys())
def test_text_bytes_and_file_agree(tmp_path: Path, given: str, expected: str) -> None:
    assert REDACTOR.text(given) == expected
    assert REDACTOR.bytes(given.encode()) == expected.encode()
    path = tmp_path / 'f'
    path.write_text(given)
    REDACTOR.file(path)
    assert path.read_text() == expected


def test_bytes_and_file_keep_bytes_that_are_not_utf8(tmp_path: Path) -> None:
    given = NOT_UTF8 + A.encode() + b'\xc3' + B.encode() + NOT_UTF8
    expected = NOT_UTF8 + b'***' + b'\xc3' + b'***' + NOT_UTF8
    assert REDACTOR.bytes(given) == expected
    path = tmp_path / 'f.bin'
    path.write_bytes(given)
    REDACTOR.file(path)
    assert path.read_bytes() == expected


def test_file_leaves_a_file_without_a_secret_unwritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / 'plain.bin'
    path.write_bytes(b'nothing secret ' + NOT_UTF8)
    written: list[Path] = []
    write_bytes = Path.write_bytes

    def spy(self: Path, data: Any) -> int:
        written.append(self)
        return write_bytes(self, data)

    monkeypatch.setattr(Path, 'write_bytes', spy)
    REDACTOR.file(path)
    assert written == []
    assert path.read_bytes() == b'nothing secret ' + NOT_UTF8


SHORT, LONGER = 'gh-secret', 'gh-secret-and-more'  # fakes, the longer containing the shorter


@pytest.mark.parametrize('secrets', [(SHORT, LONGER), (LONGER, SHORT)], ids=['shorter-first', 'longer-first'])
def test_a_secret_containing_another_is_masked_whole(tmp_path: Path, secrets: tuple[str, str]) -> None:
    """R19: whichever order the secrets come in, the longer is masked whole, and the shorter alone too."""
    redactor = Redactor(secrets)
    given, expected = f'x {LONGER} y {SHORT} z', 'x *** y *** z'
    assert redactor.text(given) == expected
    assert redactor.bytes(given.encode()) == expected.encode()
    path = tmp_path / 'f'
    path.write_text(given)
    redactor.file(path)
    assert path.read_text() == expected


def test_each_secret_is_kept_once_the_longest_first() -> None:
    """R19: duplicates once; among secrets of one length, their order."""
    assert Redactor((A, B, A, '')).secrets == (B, A)
    assert Redactor(('aa', 'bb', 'ccc')).secrets == ('ccc', 'aa', 'bb')


def test_empty_secrets_are_dropped() -> None:
    redactor = Redactor(('', A, ''))
    assert redactor.secrets == (A,)
    assert redactor.text('a b') == 'a b'
    assert redactor.bytes(b'a b') == b'a b'
    assert Redactor(()).text(f'{A} stays') == f'{A} stays'
