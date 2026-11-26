"""Library storage, exports (EPUB validity, glossary fixes) and path safety."""

import zipfile

import pytest
from lxml import etree

from gleaner.exports import export_item
from gleaner.library import Library


@pytest.fixture
def lib(tmp_path):
    return Library(tmp_path)


def test_book_exports_and_glossary(lib):
    item = lib.new_item("book", "River Tales", "https://n.example/river", author="A. Writer")
    item.data["replacements"] = [{"find": "Lin Feng", "replace": "Lin Fung"}]
    lib.save(item)
    for n in (1, 2):
        lib.write_chapter(item.id, n, {"title": f"Chapter {n}: Water", "paragraphs": [f"Lin Feng waded in ({n}) & smiled \x0b."]})
    epub = export_item(lib, item.id, "epub")
    with zipfile.ZipFile(epub) as z:
        assert z.namelist()[0] == "mimetype"
        for name in z.namelist():
            if name.endswith((".xhtml", ".opf", ".ncx")):
                etree.fromstring(z.read(name))           # every document is well-formed XML
        body = z.read("EPUB/chapter_00001.xhtml").decode()
        assert "Lin Fung" in body and "Lin Feng" not in body
    md = export_item(lib, item.id, "md").read_text()
    assert "## Chapter 2: Water" in md and "Lin Fung" in md
    assert export_item(lib, item.id, "html").read_text().count("<section") == 2


def test_article_epub_uses_plain_titles(lib):
    item = lib.new_item("articles", "Digest", "https://news.example/feed")
    lib.write_chapter(item.id, 1, {"title": "Big story", "url": "https://news.example/1", "paragraphs": ["Text"],
                                   "html": "<p>Text</p><ul><li>point</li></ul>"})
    with zipfile.ZipFile(export_item(lib, item.id, "epub")) as z:
        body = z.read("EPUB/chapter_00001.xhtml").decode()
    assert ">Big story<" in body and "Chapter 1" not in body and "<li>point</li>" in body


def test_files_item_zip_and_path_safety(lib):
    item = lib.new_item("files", "Gallery", "https://g.example/")
    path = lib.unique_file_path(item.id, "a:b?.png", "image")
    path.write_bytes(b"x")
    assert path.name == "a_b_.png"
    assert lib.unique_file_path(item.id, "a:b?.png", "image").name == "a_b_ (2).png"
    with pytest.raises(PermissionError):
        lib.resolve_inside(item.id, "../../settings.json")
    with pytest.raises(KeyError):
        lib.item_dir("../evil")
    assert "files/image/a_b_.png" in zipfile.ZipFile(export_item(lib, item.id, "zip")).namelist()
    with pytest.raises(ValueError):
        export_item(lib, item.id, "epub")


def test_settings_merge(lib):
    s = lib.save_settings({"delays": {"book": 45}, "unknown_key": 1})
    assert s["delays"]["book"] == 45 and s["delays"]["articles"] == 10.0 and "unknown_key" not in s
