"""Durable, UI-independent local library. Connections never cross threads."""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def data_directory():
    override = os.environ.get("FANQIE_LIBRARY_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return base / "FanqieNovelDownloader"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()


def source_identity(url):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("缺少有效的书籍或章节来源网址")
    path = parts.path.rstrip("/")
    host = parts.netloc.lower()
    if host == 'www.fanqienovel.com':
        host = 'fanqienovel.com'
    return urlunsplit(("https", host, path, "", ""))


def platform_id(url):
    canonical = source_identity(url)
    match = re.fullmatch(r'/(?:page|reader)/([^/]+)', urlsplit(canonical).path)
    return match.group(1) if match else canonical


def plain_text(blocks):
    return "\n\n".join(b["data"] for b in blocks if b["type"] == "text")


def safe_filename(value):
    value = re.sub(r'[\\/*?:"<>|\x00-\x1f]', '_', value).strip(' .')[:100] or '未命名'
    if value.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL'} | {
            prefix + str(i) for prefix in ('COM', 'LPT') for i in range(1, 10)}:
        value = '_' + value
    return value


SCHEMA = """
CREATE TABLE books (
 id TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
 source_url TEXT, title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
 introduction TEXT NOT NULL DEFAULT '', cover_url TEXT NOT NULL DEFAULT '',
 updated_at REAL NOT NULL, UNIQUE(source, source_id)
);
CREATE TABLE chapters (
 id TEXT PRIMARY KEY, book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
 source_id TEXT NOT NULL, source_url TEXT, ordinal INTEGER NOT NULL,
 title TEXT NOT NULL, blocks_json TEXT, text TEXT, content_hash TEXT,
 status TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '',
 in_catalog INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL,
 UNIQUE(book_id, source_id)
);
CREATE INDEX chapters_order ON chapters(book_id, in_catalog, ordinal);
CREATE TABLE tasks (
 id TEXT PRIMARY KEY, book_id TEXT REFERENCES books(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, title TEXT NOT NULL, cover_url TEXT NOT NULL DEFAULT '',
 options_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
 stage TEXT NOT NULL DEFAULT 'catalog', message TEXT NOT NULL DEFAULT '',
 current INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
 filepath TEXT NOT NULL DEFAULT '', queue_order INTEGER NOT NULL,
 target_ready INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE task_chapters (
 task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 chapter_id TEXT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
 position INTEGER NOT NULL, PRIMARY KEY(task_id, chapter_id), UNIQUE(task_id, position)
);
CREATE TABLE exports (
 id TEXT PRIMARY KEY, book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
 scope TEXT NOT NULL, format TEXT NOT NULL, split INTEGER NOT NULL,
 destination TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
 status TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '',
 updated_at REAL NOT NULL, UNIQUE(book_id, scope, format, split, destination)
);
CREATE TABLE assets (
 id TEXT PRIMARY KEY, book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
 source_url TEXT NOT NULL, path TEXT, content_hash TEXT,
 status TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '',
 UNIQUE(book_id, source_url)
);
"""


class LibraryStore:
    VERSION = 1
    MIGRATIONS = {1: SCHEMA}

    def __init__(self, root=None):
        self.root = Path(root) if root is not None else data_directory()
        self.root = self.root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "library.sqlite3"
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(str(self.path), timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def transaction(self):
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _initialize(self):
        with self.transaction() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > self.VERSION:
                raise RuntimeError("书库由更新的软件版本创建，请升级软件后再打开")
            tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if tables and version == 0:
                raise RuntimeError("无法识别已有书库结构；原文件已保留")
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("书库完整性检查失败；原文件已保留")
            if version < self.VERSION and tables:
                backup = self.root / ("library-v%d-%d.backup.sqlite3" % (version, time.time_ns()))
                with sqlite3.connect(str(backup)) as target:
                    conn.backup(target)
            conn.execute("PRAGMA journal_mode=WAL")
            for next_version in range(version + 1, self.VERSION + 1):
                # executescript performs an implicit commit; put the entire migration
                # (including its version marker) inside an explicit transaction.
                try:
                    conn.executescript("BEGIN IMMEDIATE;\n" + self.MIGRATIONS[next_version]
                                       + "\nPRAGMA user_version=%d;\nCOMMIT;" % next_version)
                except Exception:
                    conn.rollback()
                    raise

    def get_book(self, book_id):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
            return dict(row) if row else None

    def find_source(self, source, identity):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM books WHERE source=? AND source_id=?",
                               (source, identity)).fetchone()
            return dict(row) if row else None

    def list_books(self, query=""):
        with self.transaction() as conn:
            return [dict(r) for r in conn.execute("""
                SELECT b.*, COUNT(c.id) AS total,
                  COALESCE(SUM(c.status='ready'),0) AS ready
                FROM books b LEFT JOIN chapters c ON c.book_id=b.id AND c.in_catalog=1
                WHERE instr(lower(b.title),lower(?))>0 OR instr(lower(b.author),lower(?))>0
                GROUP BY b.id ORDER BY b.updated_at DESC
            """, (query, query))]

    def sync_catalog(self, info, url=None, source="fanqie", identity=None):
        url = url or info.get("source_url")
        identity = identity or platform_id(url)
        now = time.time()
        with self.transaction() as conn:
            existing = conn.execute("SELECT id FROM books WHERE source=? AND source_id=?",
                                    (source, identity)).fetchone()
            book_id = existing[0] if existing else str(uuid.uuid4())
            conn.execute("""INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source,source_id) DO UPDATE SET
                source_url=excluded.source_url,title=excluded.title,author=excluded.author,
                introduction=excluded.introduction,cover_url=excluded.cover_url,updated_at=excluded.updated_at
            """, (book_id, source, identity, url, info['title'], info.get('author', ''),
                  info.get('introduction', ''), info.get('cover_url') or '', now))
            conn.execute("UPDATE chapters SET in_catalog=0 WHERE book_id=?", (book_id,))
            seen = set()
            for index, chapter in enumerate(info.get('chapters', [])):
                chapter_url = chapter.get('url')
                chapter_key = (platform_id(chapter_url) if chapter_url else chapter.get('source_id', str(index)))
                if chapter_key in seen:
                    continue
                seen.add(chapter_key)
                conn.execute("""INSERT INTO chapters
                  (id,book_id,source_id,source_url,ordinal,title,updated_at)
                  VALUES(?,?,?,?,?,?,?) ON CONFLICT(book_id,source_id) DO UPDATE SET
                  source_url=excluded.source_url,ordinal=excluded.ordinal,title=excluded.title,
                  in_catalog=1,updated_at=excluded.updated_at
                """, (str(uuid.uuid4()), book_id, chapter_key, chapter_url,
                      chapter.get('ordinal', index), chapter['title'], now))
            return book_id

    @staticmethod
    def _chapter(row):
        result = dict(row)
        result['blocks'] = json.loads(result.pop('blocks_json') or '[]')
        return result

    CHAPTER_HEADERS = 'id,book_id,source_id,source_url,ordinal,title,content_hash,status,error,in_catalog,updated_at'

    def chapters(self, book_id, catalog_only=True, include_content=True):
        with self.transaction() as conn:
            decode = self._chapter if include_content else dict
            columns = '*' if include_content else self.CHAPTER_HEADERS
            return [decode(r) for r in conn.execute(
                "SELECT " + columns + " FROM chapters WHERE book_id=?" + (" AND in_catalog=1" if catalog_only else "")
                + " ORDER BY ordinal,id", (book_id,))]

    def get_chapter(self, chapter_id, include_content=True):
        with self.transaction() as conn:
            columns = '*' if include_content else self.CHAPTER_HEADERS
            row = conn.execute("SELECT " + columns + " FROM chapters WHERE id=?", (chapter_id,)).fetchone()
            return (self._chapter(row) if include_content else dict(row)) if row else None

    def save_content(self, chapter_id, blocks):
        if not blocks or any(b.get('type') not in ('text', 'image') or not isinstance(b.get('data'), str)
                             for b in blocks):
            raise ValueError("章节内容为空或格式不正确")
        text = plain_text(blocks)
        with self.transaction() as conn:
            conn.execute("""UPDATE chapters SET blocks_json=?,text=?,content_hash=?,
                status='ready',error='',updated_at=? WHERE id=?""",
                         (encoded(blocks), text, digest(encoded(blocks)), time.time(), chapter_id))

    def chapter_error(self, chapter_id, error, status="error"):
        with self.transaction() as conn:
            conn.execute("UPDATE chapters SET status=?,error=?,updated_at=? WHERE id=? AND status!='ready'",
                         (status, str(error), time.time(), chapter_id))

    def create_task(self, kind, options, title, book_id=None, cover_url="", task_id=None):
        task_id = task_id or str(uuid.uuid4())
        now = time.time()
        with self.transaction() as conn:
            conn.execute("""INSERT INTO tasks
                (id,book_id,kind,title,cover_url,options_json,queue_order,created_at,updated_at)
                VALUES(?,?,?,?,?,?,(SELECT COALESCE(MAX(queue_order),0)+1 FROM tasks),?,?)""",
                         (task_id, book_id, kind, title, cover_url or '', encoded(options), now, now))
        return task_id

    def update_task(self, task_id, **fields):
        allowed = {'book_id', 'title', 'cover_url', 'status', 'stage', 'message', 'current', 'total', 'filepath'}
        if set(fields) - allowed:
            raise ValueError("Unsupported task fields")
        fields['updated_at'] = time.time()
        with self.transaction() as conn:
            # A GUI pause/cancel queued just before completion must not undo the
            # worker's terminal commit after it has published the output file.
            guard = " AND status!='finished'" if fields.get('status') in ('paused', 'cancelled', 'waiting') else ''
            conn.execute("UPDATE tasks SET " + ','.join(k + '=?' for k in fields) + " WHERE id=?" + guard,
                         tuple(fields.values()) + (task_id,))

    def set_task_chapters(self, task_id, book_id, chapter_ids):
        with self.transaction() as conn:
            task = conn.execute("SELECT target_ready FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise ValueError("任务不存在")
            if task[0]:
                return
            for position, chapter_id in enumerate(chapter_ids):
                if not conn.execute("SELECT 1 FROM chapters WHERE id=? AND book_id=?", (chapter_id, book_id)).fetchone():
                    raise ValueError("章节不属于本书")
                conn.execute("INSERT INTO task_chapters VALUES(?,?,?)", (task_id, chapter_id, position))
            conn.execute("UPDATE tasks SET book_id=?,target_ready=1,total=?,updated_at=? WHERE id=?",
                         (book_id, len(chapter_ids), time.time(), task_id))

    def task_chapters(self, task_id, include_content=True):
        with self.transaction() as conn:
            decode = self._chapter if include_content else dict
            columns = 'c.*' if include_content else ','.join('c.' + col for col in self.CHAPTER_HEADERS.split(','))
            return [decode(r) for r in conn.execute("SELECT " + columns + """ FROM chapters c
                JOIN task_chapters t ON t.chapter_id=c.id WHERE t.task_id=? ORDER BY t.position""", (task_id,))]

    @staticmethod
    def _task(row):
        result = dict(row)
        result['options'] = json.loads(result.pop('options_json'))
        return result

    def get_task(self, task_id):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return self._task(row) if row else None

    def list_tasks(self):
        with self.transaction() as conn:
            return [self._task(r) for r in conn.execute("SELECT * FROM tasks ORDER BY queue_order")]

    def recover_tasks(self):
        with self.transaction() as conn:
            conn.execute("""UPDATE tasks SET status='paused',message='上次任务已暂停，点击继续',updated_at=?
                         WHERE status IN ('waiting','running','verifying')""", (time.time(),))
            conn.execute("UPDATE chapters SET status='pending' WHERE status='fetching'")

    def delete_task(self, task_id):
        with self.transaction() as conn:
            conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))

    def delete_book(self, book_id):
        # Content-addressed images can be shared; remove only files no longer referenced.
        with self.transaction() as conn:
            paths = [r[0] for r in conn.execute("SELECT path FROM assets WHERE book_id=? AND path IS NOT NULL", (book_id,))]
            conn.execute("DELETE FROM books WHERE id=?", (book_id,))
            orphaned = [p for p in paths if not conn.execute("SELECT 1 FROM assets WHERE path=?", (p,)).fetchone()]
        for relative in orphaned:
            path = self.asset_path(relative)
            if path and path.is_file():
                path.unlink()

    def asset_path(self, relative):
        if not relative:
            return None
        path = (self.root / relative).resolve()
        if self.root not in path.parents:
            raise ValueError("无效的资源路径")
        return path

    def get_asset(self, book_id, url):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM assets WHERE book_id=? AND source_url=?", (book_id, url)).fetchone()
            return dict(row) if row else None

    def asset_bytes(self, book_id, url):
        asset = self.get_asset(book_id, url)
        path = self.asset_path(asset['path']) if asset and asset['status'] == 'ready' else None
        return path.read_bytes() if path and path.is_file() else None

    def save_asset(self, book_id, url, data=None, error=""):
        relative = content_hash = None
        if data:
            content_hash = digest(data)
            folder = self.root / 'assets'
            folder.mkdir(exist_ok=True)
            relative = 'assets/' + content_hash
            target = self.asset_path(relative)
            if not target.exists():
                temp = folder / (content_hash + '.' + uuid.uuid4().hex + '.tmp')
                try:
                    with temp.open('wb') as handle:
                        handle.write(data)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temp, target)
                finally:
                    temp.unlink(missing_ok=True)
        with self.transaction() as conn:
            conn.execute("""INSERT INTO assets VALUES(?,?,?,?,?,?,?)
              ON CONFLICT(book_id,source_url) DO UPDATE SET path=excluded.path,
              content_hash=excluded.content_hash,status=excluded.status,error=excluded.error""",
                         (str(uuid.uuid4()), book_id, url, relative, content_hash,
                          'ready' if data else 'error', str(error)))
