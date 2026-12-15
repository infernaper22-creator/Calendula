#!/usr/bin/env python3
"""Offline validation for the banner-art importer; makes no network requests."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
path = ROOT / "tools" / "import_gacha_banner_art.py"
spec = importlib.util.spec_from_file_location("banner_importer", path)
module = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(module)

catalog = module.get_catalog()
assert catalog, "No gacha entries found in the configured master.mdb"
ids = {row["id"] for row in catalog}
assert 50011 not in ids and 50012 not in ids, "Broad guaranteed pools must not be matched as rate-up banners"

sample = {"title": "Spotlight Pretty Derby Scout", "characters": ["Special Week"], "start": 1792533600}
html = '<section><p>Start 20 Oct 2026</p><img src="https://media.gametora.com/test/banner.png" alt="Special Week"></section>'
candidates = module.extract_image_candidates(html, module.SOURCES["gametora"])
assert len(candidates) == 1
assert module.candidate_score(candidates[0], sample) >= 100
wrong_date = dict(sample, start=1792620000)
assert module.candidate_score(candidates[0], wrong_date) == 0, "A different release date must not match"
wrong_character = dict(sample, characters=["Twin Turbo"])
assert module.candidate_score(candidates[0], wrong_character) == 0, "A different featured character must not match"

png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 1200, 400) + b"\x08\x06\x00\x00\x00"
assert module.image_dimensions_png(png) == (1200, 400)
print({"passed": True, "catalog_rateup_banners": len(catalog), "broad_pools_excluded": [50011, 50012],
       "date_and_character_matching": True, "network_requests": 0})
