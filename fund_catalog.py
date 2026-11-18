from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
import unicodedata

from market import download

URL = "https://fund.eastmoney.com/js/fundcode_search.js"
CACHE_NAME = "fund-catalog.cache.json"
CACHE_TTL = 24 * 60 * 60


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


@dataclass(frozen=True)
class FundEntry:
    code: str
    initials: str
    name: str
    kind: str
    pinyin: str


class Catalog:
    def __init__(self, rows=()):
        self.entries = {}
        for row in rows:
            if (not isinstance(row, list) or len(row) != 5
                    or not all(isinstance(value, str) for value in row)):
                continue
            entry = FundEntry(*row)
            if re.fullmatch(r"[0-9]{6}", entry.code) and entry.name.strip():
                self.entries.setdefault(entry.code, entry)
        self.index = [(entry, tuple(map(normalized, (entry.name, entry.initials, entry.pinyin))))
                      for entry in self.entries.values()]

    def suggest(self, query, limit=12):
        query = normalized(query)
        if not query:
            return []
        if query.isascii() and query.isdigit():
            return sorted((entry for entry in self.entries.values() if entry.code.startswith(query)),
                          key=lambda entry: entry.code)[:limit]
        matches = []
        for entry, keys in self.index:
            if query in keys:
                rank = 0
            elif any(key.startswith(query) for key in keys):
                rank = 1
            elif query in keys[0]:
                rank = 2
            else:
                continue
            matches.append((rank, len(entry.name), entry.code, entry))
        return [item[-1] for item in sorted(matches)[:limit]]


def read_catalog(path):
    if path is None:
        return Catalog(), False
    try:
        with path.open(encoding="utf-8") as file:
            catalog = Catalog(json.load(file))
        return catalog, bool(catalog.entries) and time.time() - path.stat().st_mtime < CACHE_TTL
    except (OSError, ValueError, TypeError):
        return Catalog(), False


def fetch_catalog(path):
    text = download(URL)
    match = re.fullmatch(r"\s*var\s+r\s*=\s*(\[.*\])\s*;?\s*", text, flags=re.DOTALL)
    if not match:
        raise ValueError("基金目录格式异常")
    rows = json.loads(match[1])
    catalog = Catalog(rows)
    if not catalog.entries:
        raise ValueError("基金目录为空")
    if path is not None:
        try:
            _save(path, rows)
        except OSError:
            pass
    return catalog


def _save(path, rows):
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as file:
            temp = Path(file.name)
            json.dump(rows, file, ensure_ascii=False, separators=(",", ":"))
        os.replace(temp, path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)
