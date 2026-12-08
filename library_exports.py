"""Offline exports. Only this module publishes files outside the library."""
import json
import logging
import os
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from library_store import digest, encoded, safe_filename


class CachedImages:
    def __init__(self, store, book_id):
        self.store, self.book_id = store, book_id
        self.missing = set()

    def get_image_content(self, url):
        data = self.store.asset_bytes(self.book_id, url)
        if not data:
            self.missing.add(url)
        return data


class LibraryExporter:
    def __init__(self, store):
        self.store = store

    def _reserve(self, book, chapter_ids, fmt, destination, split):
        all_ids = [c['id'] for c in self.store.chapters(book['id'], include_content=False)]
        scope = 'all' if chapter_ids == all_ids else digest(encoded(chapter_ids))
        destination = os.path.normcase(str(Path(destination).resolve()))
        with self.store.transaction() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute("""SELECT * FROM exports WHERE book_id=? AND scope=?
                    AND format=? AND split=? AND destination=?""",
                               (book['id'], scope, fmt, int(split), destination)).fetchone()
            if row:
                return dict(row)
            name = safe_filename(book['title'])
            if scope != 'all':
                name += '__选章_' + scope[:8]
            extension = '' if split else '.' + fmt
            candidate = Path(destination) / (name + extension)
            number = 0
            while candidate.exists() or conn.execute('SELECT 1 FROM exports WHERE path=?',
                                                     (os.path.normcase(str(candidate)),)).fetchone():
                number += 1
                candidate = Path(destination) / (name + '__' + book['id'][:8]
                                                   + (('_%d' % number) if number > 1 else '') + extension)
            export_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO exports
                (id,book_id,scope,format,split,destination,path,updated_at) VALUES(?,?,?,?,?,?,?,?)""",
                         (export_id, book['id'], scope, fmt, int(split), destination,
                          os.path.normcase(str(candidate)), time.time()))
            return dict(conn.execute('SELECT * FROM exports WHERE id=?', (export_id,)).fetchone())

    def export_book(self, book_id, chapter_ids, format, destination, split_files=False,
                    control_callback=None, progress_callback=None):
        from downloader import TxtFormatter, MdFormatter, EpubFormatter

        formats = {'txt': TxtFormatter, 'md': MdFormatter, 'epub': EpubFormatter}
        if format not in formats:
            raise ValueError('不支持的导出格式')
        if not chapter_ids or len(set(chapter_ids)) != len(chapter_ids):
            raise ValueError('请选择至少一个不重复的章节')
        book = self.store.get_book(book_id)
        if not book:
            raise ValueError('书籍不存在')
        chapters = [self.store.get_chapter(cid, include_content=False) for cid in chapter_ids]
        if any(not c or c['book_id'] != book_id or c['status'] != 'ready' for c in chapters):
            raise ValueError('所选章节尚未全部下载成功，请先补齐或仅选择已完成章节')
        split_files = bool(split_files and format != 'epub')
        Path(destination).mkdir(parents=True, exist_ok=True)
        record = self._reserve(book, chapter_ids, format, destination, split_files)
        output = Path(record['path'])
        adapter = CachedImages(self.store, book_id)
        formatter = formats[format]()
        context = None
        try:
            with self.store.transaction() as conn:
                conn.execute("UPDATE exports SET status='running',error='' WHERE id=?", (record['id'],))
            # A sibling staging directory keeps os.replace on the same filesystem.
            with tempfile.TemporaryDirectory(prefix='.fanqie-export-', dir=str(output.parent)) as staging, ExitStack() as cleanup:
                info = dict(book, output_name='book')
                context = formatter.initialize(info, staging, split_files, downloader=adapter)
                if context.get('file_handle'):
                    cleanup.callback(context['file_handle'].close)
                for index, header in enumerate(chapters):
                    chapter = self.store.get_chapter(header['id'])
                    if control_callback:
                        control_callback()
                    formatter.write_chapter(context, {'title': chapter['title']},
                                            chapter['blocks'], chapter['ordinal'])
                    if progress_callback:
                        progress_callback(index + 1, len(chapters), '导出：' + chapter['title'])
                rendered = Path(formatter.finalize(context))
                if control_callback:
                    control_callback()
                if split_files:
                    output.mkdir(exist_ok=True)
                    # Only clean obsolete files listed in OUR manifest, never user files.
                    manifest = output / '.fanqie-export.json'
                    old_names = []
                    if manifest.is_file():
                        try:
                            old_names = json.loads(manifest.read_text(encoding='utf-8')).get('files', [])
                        except (ValueError, OSError):
                            pass
                    names = []
                    for file in rendered.iterdir():
                        if control_callback:
                            control_callback()
                        names.append(file.name)
                        os.replace(file, output / file.name)
                    for name in set(old_names) - set(names):
                        if Path(name).name == name:
                            (output / name).unlink(missing_ok=True)
                    temp_manifest = Path(staging) / 'manifest.json'
                    temp_manifest.write_text(encoded({'book_id': book_id, 'files': names}), encoding='utf-8')
                    os.replace(temp_manifest, manifest)
                else:
                    with rendered.open('r+b') as handle:
                        os.fsync(handle.fileno())
                    os.replace(rendered, output)
            warning = '缺少 %d 张缓存图片，已保留图片占位提示' % len(adapter.missing) if adapter.missing else ''
            if warning:
                logging.warning(warning)
            with self.store.transaction() as conn:
                conn.execute("UPDATE exports SET status='finished',error=?,updated_at=? WHERE id=?",
                             (warning, time.time(), record['id']))
            return str(output), warning
        except Exception as exc:
            if context and context.get('file_handle') and not context['file_handle'].closed:
                context['file_handle'].close()
            with self.store.transaction() as conn:
                conn.execute("UPDATE exports SET status='error',error=?,updated_at=? WHERE id=?",
                             (str(exc), time.time(), record['id']))
            raise
