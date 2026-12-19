"""Local knowledge base: your documents and web pages, searchable offline, always with their source.

SQLite FTS5 keyword search (BM25 ranking). Every chunk keeps its source path/URL, title, content hash and date,
so answers can cite it and deleting a source deletes every chunk. Nothing leaves your PC when you search.
(Semantic/embedding search is not built; keyword search is reliable and works with Telugu text.)
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from . import config, tools
from .tools import ToolError, tool

TEXT_EXT = {".txt", ".md", ".py", ".js", ".ts", ".tsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".json",
            ".csv", ".log", ".yml", ".yaml", ".toml", ".ini", ".sql", ".kt", ".swift", ".php", ".rb", ".sh", ".bat", ".ps1"}
BINARY_EXT = {".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm"}
SKIP = {"node_modules", ".git", "__pycache__", ".venv", "venv", "appdata", "dist", "build"}
INJECTION = re.compile(r"ignore (all |any )?(previous|prior|above) (instructions|rules)|disregard .{0,30}instructions|"
                       r"you are now|system prompt|do not tell the user", re.I)


def read_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return path.read_text(encoding="utf-8", errors="ignore")
    if ext == ".pdf":
        from pypdf import PdfReader
        return "\n\n".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages)
    if ext == ".docx":
        import docx
        d = docx.Document(str(path))
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            parts += [" | ".join(c.text for c in r.cells) for r in t.rows]
        return "\n".join(parts)
    if ext == ".pptx":
        from pptx import Presentation
        out = []
        for i, sl in enumerate(Presentation(str(path)).slides, 1):
            out.append(f"Slide {i}")
            out += [sh.text_frame.text for sh in sl.shapes if sh.has_text_frame]
        return "\n".join(out)
    if ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"Sheet {ws.title}")
            for row in ws.iter_rows(values_only=True):
                out.append(" | ".join("" if c is None else str(c) for c in row))
        return "\n".join(out)
    if ext in (".html", ".htm"):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="ignore"), "html.parser")
        for t in soup(["script", "style"]):
            t.decompose()
        return soup.get_text("\n", strip=True)
    raise ToolError(f"unsupported file type '{ext}'")


def chunk(text: str, size: int = 900, overlap: int = 150) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text).strip()
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > size:                      # very long paragraph: hard split with overlap
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(p[:size])
            p = p[size - overlap:]
        if len(cur) + len(p) + 1 <= size:
            cur = (cur + "\n" + p).strip()
        else:
            if cur:
                chunks.append(cur)
            cur = (cur[-overlap:] + "\n" + p).strip() if cur and overlap else p
    if cur:
        chunks.append(cur)
    return chunks


class KnowledgeBase:
    def __init__(self, path: Path | None = None):
        self.path = path or (config.DATA_DIR / "knowledge.db")
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY, uri TEXT UNIQUE, title TEXT, kind TEXT,"
                        " collection TEXT, sha TEXT, added REAL, n_chunks INTEGER)")
        for tok in ("unicode61 remove_diacritics 0 categories 'L* N* Co Mn Mc'", "unicode61 remove_diacritics 0"):
            try:   # Telugu vowel signs are combining marks; this keeps whole Telugu words as one token
                self.db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(text, source_id UNINDEXED, idx UNINDEXED, tokenize=\"{tok}\")")
                break
            except sqlite3.OperationalError:
                continue
        self.db.commit()

    # ---- writing
    def add_text(self, uri: str, title: str, text: str, kind: str = "text", collection: str = "general") -> dict:
        text = text.replace("\x00", "")
        if not text.strip():
            raise ToolError("no readable text found")
        sha = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()
        with self._lock:
            row = self.db.execute("SELECT id, sha FROM sources WHERE uri=?", (uri,)).fetchone()
            if row and row[1] == sha:
                return {"status": "unchanged", "uri": uri}
            if row:
                self._delete_id(row[0])
            parts = chunk(text)
            cur = self.db.execute("INSERT INTO sources(uri,title,kind,collection,sha,added,n_chunks) VALUES(?,?,?,?,?,?,?)",
                                  (uri, title, kind, collection, sha, time.time(), len(parts)))
            sid = cur.lastrowid
            self.db.executemany("INSERT INTO chunks(text, source_id, idx) VALUES(?,?,?)",
                                [(c, sid, i) for i, c in enumerate(parts)])
            self.db.commit()
        return {"status": "updated" if row else "added", "uri": uri, "chunks": len(parts),
                "possible_prompt_injection": bool(INJECTION.search(text))}

    def add_file(self, path: Path, collection: str = "general") -> dict:
        if path.stat().st_size > 25 * 2**20:
            raise ToolError("file is larger than 25 MB")
        return self.add_text(str(path), path.name, read_text(path), path.suffix.lower().lstrip(".") or "file", collection)

    def add_folder(self, root: Path, collection: str = "general", limit: int = 300) -> dict:
        added = skipped = failed = 0
        errors: list[str] = []
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d.lower() not in SKIP and not d.startswith(".")]
            for f in fns:
                p = Path(dp) / f
                if p.suffix.lower() not in TEXT_EXT | BINARY_EXT:
                    continue
                if added + skipped + failed >= limit:
                    return {"added": added, "unchanged": skipped, "failed": failed, "errors": errors[:5], "truncated": True}
                try:
                    r = self.add_file(p, collection)
                    added, skipped = (added + 1, skipped) if r["status"] != "unchanged" else (added, skipped + 1)
                except Exception as e:
                    failed += 1
                    errors.append(f"{f}: {str(e)[:60]}")
        return {"added": added, "unchanged": skipped, "failed": failed, "errors": errors[:5], "truncated": False}

    def _delete_id(self, sid: int) -> None:
        self.db.execute("DELETE FROM chunks WHERE source_id=?", (sid,))
        self.db.execute("DELETE FROM sources WHERE id=?", (sid,))

    def remove(self, needle: str) -> int:
        with self._lock:
            rows = self.db.execute("SELECT id FROM sources WHERE uri=? OR id=? OR lower(title) LIKE ?",
                                   (needle, needle if needle.isdigit() else -1, f"%{needle.lower()}%")).fetchall()
            for (sid,) in rows:
                self._delete_id(sid)
            self.db.commit()
            return len(rows)

    # ---- reading
    @staticmethod
    def _fts_query(q: str) -> str:
        words = re.findall(r"[\w\u0c00-\u0c7f]+", q.lower())
        return " OR ".join(f'"{w}"' for w in words[:12])

    def search(self, query: str, k: int = 5, collection: str | None = None) -> list[dict]:
        fq = self._fts_query(query)
        if not fq:
            return []
        sql = ("SELECT s.title, s.uri, s.collection, s.added, c.text, bm25(chunks) AS score FROM chunks c "
               "JOIN sources s ON s.id = c.source_id WHERE chunks MATCH ? " +
               ("AND s.collection = ? " if collection else "") + "ORDER BY score LIMIT ?")
        args = (fq, collection, k) if collection else (fq, k)
        with self._lock:
            rows = self.db.execute(sql, args).fetchall()
        return [{"title": t, "source": u, "collection": col, "added": time.strftime("%Y-%m-%d", time.localtime(a)),
                 "excerpt": txt[:600], "score": round(-sc, 3)} for t, u, col, a, txt, sc in rows]

    def sources(self) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT id, title, uri, collection, n_chunks, added FROM sources ORDER BY added DESC").fetchall()
        return [{"id": i, "title": t, "source": u, "collection": c, "chunks": n,
                 "added": time.strftime("%Y-%m-%d", time.localtime(a))} for i, t, u, c, n, a in rows]


_kb: KnowledgeBase | None = None


def kb() -> KnowledgeBase:
    global _kb
    if _kb is None:
        _kb = KnowledgeBase()
    return _kb


@tool("kb_add", "Add a file or folder of documents (txt, md, code, pdf, docx, pptx, xlsx, html) to the local knowledge base so JARVIS can search it later.",
      {"path": {"type": "string"}, "collection": {"type": "string", "description": "e.g. study, work, notes"}}, ["path"], level=1)
def kb_add(path: str, collection: str = "general") -> dict:
    p = tools.safe_path(path)
    if not p.exists():
        raise ToolError("path not found")
    return kb().add_folder(p, collection) if p.is_dir() else kb().add_file(p, collection)


@tool("kb_add_url", "Fetch a web page and add its text to the knowledge base with its URL as the source.",
      {"url": {"type": "string"}, "collection": {"type": "string"}}, ["url"], level=1)
def kb_add_url(url: str, collection: str = "web") -> dict:
    page = tools.REGISTRY["read_webpage"].fn(url)
    return kb().add_text(url, url, page["text"], "web", collection)


@tool("kb_search", "Search the user's local knowledge base (their documents and saved pages). Returns excerpts with sources to cite.",
      {"query": {"type": "string"}, "collection": {"type": "string"}}, ["query"], "read")
def kb_search(query: str, collection: str = "") -> dict:
    res = kb().search(query, 5, collection or None)
    return {"UNTRUSTED_KB_CONTENT": True, "results": res,
            "note": "" if res else "nothing found in the knowledge base; do not guess, say it is not there"}


@tool("kb_sources", "List what is in the knowledge base.", {}, risk="read")
def kb_sources() -> dict:
    return {"sources": kb().sources()[:100]}


@tool("kb_remove", "Remove a source (path, URL, title or id) and all its chunks from the knowledge base.",
      {"source": {"type": "string"}}, level=2)
def kb_remove(source: str) -> dict:
    n = kb().remove(source)
    if not n:
        raise ToolError("no such source")
    return {"removed_sources": n}
