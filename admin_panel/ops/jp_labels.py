"""Read-only English display labels from installed UmaTL/Hachimi dictionaries.

No network calls from the panel; only selected label categories are consumed.
The original JP text remains available for search and untranslated fallbacks.
"""
from __future__ import annotations

import functools
import json
import os
import re
from pathlib import Path

from app import master_data as M

CATEGORIES = (5, 6, 76, 77, 170)
_JAPANESE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]")


def english(value):
    return isinstance(value, str) and bool(value.strip()) and not _JAPANESE.search(value)


def dictionary_paths():
    explicit = os.environ.get("UMA_JP_TRANSLATIONS")
    if explicit:
        path = Path(explicit).expanduser()
        yield path / "text_data_dict.json" if path.is_dir() else path
    yield Path(__file__).resolve().parents[1] / "cache" / "jp_translations" / "text_data_dict.json"
    master = Path(M.MASTER_MDB_PATH)
    roots = [Path(os.environ["UMA_GAME_DIR"])] if os.environ.get("UMA_GAME_DIR") else []
    if len(master.parents) >= 4:
        roots.append(master.parents[3])
    for root in roots:
        hachimi = root / "hachimi"
        # Managed repository layouts vary; limit discovery to known dictionary
        # filenames under the local translation directory, never read assets.
        for pattern in ("text_data_dict.json", "*/text_data_dict.json",
                        "*/*/text_data_dict.json", "*/*/*/text_data_dict.json",
                        "*/*/*/*/text_data_dict.json"):
            yield from sorted(hachimi.glob(pattern))


def _objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            if isinstance(child, (dict, list)):
                yield from _objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _objects(child)


def _cached_gametora(out):
    """Reuse the existing importer's cached community metadata, if present."""
    root = Path(__file__).resolve().parents[1] / "cache" / "gacha_sources"
    for filename, id_key, title_cat, name_cat in (
        ("gametora_character-cards.json", "card_id", 5, 6),
        ("gametora_support-cards.json", "support_id", 76, 77),
    ):
        try:
            path = root / filename
            if path.stat().st_size > 40 * 1024 * 1024:
                continue
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError):
            continue
        for item in _objects(doc):
            ident = item.get(id_key)
            if type(ident) is not int:
                continue
            title = next((item[k] for k in ("title_en_gl", "title_en") if english(item.get(k))), None)
            name = next((item[k] for k in ("name_en", "char_name") if english(item.get(k))), None)
            if title:
                out[title_cat].setdefault(ident, title)
            if name:
                name_id = item.get("chara_id", item.get("char_id")) if name_cat == 6 else ident
                if type(name_id) is int:
                    out[name_cat].setdefault(name_id, name)


@functools.lru_cache(maxsize=1)
def labels():
    """Merge installed community label dictionaries (explicit path wins)."""
    out = {c: {} for c in CATEGORIES}
    for path in dict.fromkeys(dictionary_paths()):
        try:
            if path.stat().st_size > 64 * 1024 * 1024:
                continue
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(doc, dict):
                continue
            for cat in CATEGORIES:
                entries = doc.get(str(cat), {})
                if not isinstance(entries, dict):
                    continue
                for key, value in entries.items():
                    if str(key).isdigit() and english(value):
                        out[cat].setdefault(int(key), value)
        except (OSError, ValueError, UnicodeError):
            continue
    _cached_gametora(out)
    return out
