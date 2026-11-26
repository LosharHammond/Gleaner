"""On-disk library: settings, items (books, article collections, file sets) and their chapters/files.

Layout::

    <library>/
      settings.json
      items/<item-id>/item.json          metadata + kind-specific data
      items/<item-id>/chapters/0001.json text items (book, articles, wiki, mirror)
      items/<item-id>/files/...          file items (files, podcast, media, archive)
      items/<item-id>/exports/...        generated EPUB/MD/TXT/JSON/HTML
      items/<item-id>/audio/...          generated audiobook
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

TEXT_KINDS = {"book", "articles", "wiki", "mirror", "brief"}
FILE_KINDS = {"files", "podcast", "media", "archive"}
LINK_KINDS = {"links"}          # saved cards that play in the platform's own player (nothing downloaded)
ALL_KINDS = TEXT_KINDS | FILE_KINDS | LINK_KINDS

DEFAULT_SETTINGS: dict[str, Any] = {
    "browser_mode": "cdp",            # "cdp" (your Chrome) or "profile" (separate Playwright window)
    "cdp_url": "http://localhost:9222",
    "auto_start_chrome": True,
    "delays": {"book": 30.0, "articles": 10.0, "mirror": 5.0, "files": 1.5, "api": 0.5},
    "jitter": 2.0,
    "retries": 3,
    "autoupdate_enabled": False,
    "autoupdate_time": "07:30",
    "tts_voice": "",
    "tts_rate": 0,
    "theme": "dusk",
    "max_file_mb": 4096,
    "youtube_api_key": "",
    "discover_language": "en",
    "discover_sources": {},
    "llm_provider": "none",        # none | anthropic | openai (any OpenAI-compatible endpoint, e.g. Ollama)
    "llm_api_key": "",
    "llm_base_url": "",
    "llm_model": "",
}

_lock = threading.RLock()


def default_library_root() -> Path:
    env = os.environ.get("GLEANER_LIBRARY")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Gleaner Library"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def slugify(text: str, limit: int = 60) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()
    return (slug[:limit].strip("-") or "item")


def safe_filename(name: str, limit: int = 120) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name or "").strip(" .")
    if not name:
        name = "file"
    stem, dot, ext = name.rpartition(".")
    if dot and len(ext) <= 8 and stem:
        return stem[: limit - len(ext) - 1] + "." + ext
    return name[:limit]


@dataclass
class Item:
    id: str
    kind: str
    title: str
    source_url: str = ""
    author: str = ""
    description: str = ""
    site: str = ""
    cover_file: str | None = None
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    data: dict[str, Any] = field(default_factory=dict)  # kind-specific (chapter refs, files manifest, options …)

    def to_json(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> "Item":
        known = {k: raw[k] for k in cls.__dataclass_fields__ if k in raw}
        return cls(**known)


class Library:
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or default_library_root()).expanduser().resolve()
        (self.root / "items").mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- settings
    @property
    def settings_path(self) -> Path:
        return self.root / "settings.json"

    def settings(self) -> dict[str, Any]:
        merged = json.loads(json.dumps(DEFAULT_SETTINGS))
        try:
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            for key, value in saved.items():
                if isinstance(value, dict) and isinstance(merged.get(key), dict):
                    merged[key].update(value)
                else:
                    merged[key] = value
        except (OSError, ValueError):
            pass
        return merged

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with _lock:
            current = self.settings()
            for key, value in patch.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                if isinstance(value, dict) and isinstance(current.get(key), dict):
                    current[key].update(value)
                else:
                    current[key] = value
            _atomic_write(self.settings_path, json.dumps(current, indent=2))
            return current

    # ---------------------------------------------------------------- items
    def item_dir(self, item_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9-]{1,100}", item_id or ""):
            raise KeyError(item_id)
        return self.root / "items" / item_id

    def new_item(self, kind: str, title: str, source_url: str = "", **extra: Any) -> Item:
        base = slugify(title)[:48]
        item_id = f"{base}-{uuid.uuid4().hex[:6]}"
        item = Item(id=item_id, kind=kind, title=title or "Untitled", source_url=source_url, **extra)
        self.save(item)
        return item

    def find_by_source(self, kind: str, source_url: str) -> Item | None:
        for item in self.items():
            if item.kind == kind and item.source_url == source_url:
                return item
        return None

    def save(self, item: Item) -> None:
        with _lock:
            item.updated = time.time()
            _atomic_write(self.item_dir(item.id) / "item.json", json.dumps(item.to_json(), ensure_ascii=False, indent=2))

    def get(self, item_id: str) -> Item:
        path = self.item_dir(item_id) / "item.json"
        try:
            return Item.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise KeyError(item_id) from exc

    def items(self) -> list[Item]:
        out: list[Item] = []
        for path in (self.root / "items").glob("*/item.json"):
            try:
                out.append(Item.from_json(json.loads(path.read_text(encoding="utf-8"))))
            except (OSError, ValueError, TypeError):
                continue
        out.sort(key=lambda i: i.updated, reverse=True)
        return out

    def delete(self, item_id: str) -> None:
        import shutil

        directory = self.item_dir(item_id)
        if directory.exists():
            shutil.rmtree(directory)

    # ---------------------------------------------------------------- chapters (text items)
    def chapter_path(self, item_id: str, number: int) -> Path:
        return self.item_dir(item_id) / "chapters" / f"{number:04d}.json"

    def has_chapter(self, item_id: str, number: int) -> bool:
        data = self.read_chapter(item_id, number)
        return bool(data and (data.get("paragraphs") or data.get("html")))

    def write_chapter(self, item_id: str, number: int, data: dict[str, Any]) -> None:
        data = dict(data)
        data["chapter_number"] = number
        data.setdefault("paragraphs", [])
        data["raw_text"] = "\n\n".join(data["paragraphs"])
        data["saved_at"] = time.time()
        _atomic_write(self.chapter_path(item_id, number), json.dumps(data, ensure_ascii=False, indent=2))
        md = f"# {data.get('title') or f'Chapter {number}'}\n\n" + "\n\n".join(data["paragraphs"]) + "\n"
        _atomic_write(self.chapter_path(item_id, number).with_suffix(".md"), md)

    def read_chapter(self, item_id: str, number: int) -> dict[str, Any] | None:
        try:
            return json.loads(self.chapter_path(item_id, number).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def chapter_numbers(self, item_id: str) -> list[int]:
        folder = self.item_dir(item_id) / "chapters"
        nums = []
        for p in folder.glob("*.json"):
            if p.stem.isdigit():
                nums.append(int(p.stem))
        return sorted(nums)

    def iter_chapters(self, item_id: str) -> Iterator[dict[str, Any]]:
        for n in self.chapter_numbers(item_id):
            data = self.read_chapter(item_id, n)
            if data:
                yield data

    # ---------------------------------------------------------------- files
    def files_dir(self, item_id: str) -> Path:
        return self.item_dir(item_id) / "files"

    def unique_file_path(self, item_id: str, name: str, subdir: str = "") -> Path:
        folder = self.files_dir(item_id) / subdir if subdir else self.files_dir(item_id)
        folder.mkdir(parents=True, exist_ok=True)
        name = safe_filename(name)
        path = folder / name
        stem, suffix = path.stem, path.suffix
        counter = 2
        while path.exists():
            path = folder / f"{stem} ({counter}){suffix}"
            counter += 1
        return path

    def resolve_inside(self, item_id: str, relative: str) -> Path:
        """Resolve a path inside an item folder, refusing anything that escapes it."""
        base = self.item_dir(item_id).resolve()
        target = (base / relative).resolve()
        if base != target and base not in target.parents:
            raise PermissionError(relative)
        return target

    # ---------------------------------------------------------------- summaries
    def summary(self, item: Item) -> dict[str, Any]:
        info = item.to_json()
        info.pop("data", None)
        data = item.data
        if item.kind in TEXT_KINDS:
            nums = self.chapter_numbers(item.id)
            info["downloaded"] = len(nums)
            info["total"] = data.get("total") or len(data.get("refs", [])) or len(nums)
            info["new_available"] = data.get("new_available", 0)
            info["words"] = data.get("words", 0)
        elif item.kind in LINK_KINDS:
            info["downloaded"] = info["total"] = len(data.get("links", []))
            info["bytes"] = 0
        else:
            files = data.get("files", [])
            info["downloaded"] = sum(1 for f in files if f.get("saved"))
            info["total"] = len(files)
            info["bytes"] = sum(int(f.get("bytes") or 0) for f in files if f.get("saved"))
            info["new_available"] = data.get("new_available", 0)
        info["follow_updates"] = bool(data.get("follow_updates"))
        info["has_audio"] = (self.item_dir(item.id) / "audio").exists()
        info["cover_url"] = f"/api/items/{item.id}/cover?v={int(item.updated)}" if item.cover_file else None
        return info
