import base64
import copy
import sqlite3
from pathlib import Path

import pytest
from ebooklib import epub, ITEM_IMAGE

from downloader import FanqieDownloader, ChapterAccessError, ChapterFetchError, VerificationError
from library_store import LibraryStore
from library_service import LibraryService, DownloadCancelled
from library_exports import LibraryExporter
from library_import import scan_import, import_draft


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aG1sAAAAASUVORK5CYII=')


def book_info(book='1', count=3, title='测试小说'):
    return dict(source_url='https://fanqienovel.com/page/' + book, title=title, author='作者',
                introduction='第一行简介\n第二行简介', cover_url='',
                chapters=[dict(title='第%d章 标题' % (i + 1), url='https://fanqienovel.com/reader/%s_%s' % (book, i))
                          for i in range(count)])


class FakeDownloader:
    def __init__(self, info, fail=None):
        self.info, self.fail = info, fail
        self.calls, self.image_calls, self.catalog_calls = [], [], 0
        self.store = None

    def get_book_info(self, url):
        self.catalog_calls += 1
        return copy.deepcopy(self.info)

    def get_chapter_content(self, url):
        self.calls.append(url)
        if url == self.fail:
            raise ChapterAccessError('无权访问')
        return [{'type': 'text', 'data': '正文：' + url.rsplit('/', 1)[-1]}]

    def get_image_content(self, url):
        self.image_calls.append(url)
        return PNG


def task(store, info, output, **kwargs):
    options = dict(book_url=info['source_url'], save_dir=str(output), fmt='txt', delay=0)
    options.update(kwargs)
    return store.create_task('single', options, info['title'])


def ready_book(store, info=None, image=False):
    info = info or book_info()
    bid = store.sync_catalog(info)
    for chapter in store.chapters(bid):
        blocks = [{'type': 'text', 'data': '他说：“你好。”\n下一行。'}]
        if image:
            blocks += [{'type': 'image', 'data': 'https://example.test/image.png'},
                       {'type': 'text', 'data': '图片后的正文。'}]
        store.save_content(chapter['id'], blocks)
    if image:
        store.save_asset(bid, 'https://example.test/image.png', PNG)
    return bid


def test_stable_identity_rename_reorder_and_frozen_targets(tmp_path):
    store = LibraryStore(tmp_path / 'data')
    info = book_info()
    bid = ready_book(store, info)
    original = store.chapters(bid)
    tid = task(store, info, tmp_path / 'out')
    store.set_task_chapters(tid, bid, [c['id'] for c in original])
    changed = copy.deepcopy(info)
    changed['title'] = '改名之后'
    changed['chapters'] = [info['chapters'][2], info['chapters'][0], info['chapters'][2]]
    assert store.sync_catalog(changed) == bid
    assert [c['id'] for c in store.chapters(bid)] == [original[2]['id'], original[0]['id']]
    assert [c['id'] for c in store.task_chapters(tid)] == [c['id'] for c in original]
    assert all(c['status'] == 'ready' for c in store.task_chapters(tid))
    assert store.sync_catalog(book_info('2')) != bid


def test_content_write_rolls_back_on_disk_style_failure(tmp_path):
    store = LibraryStore(tmp_path)
    bid = store.sync_catalog(book_info())
    cid = store.chapters(bid)[0]['id']
    with store.transaction() as conn:
        conn.execute("CREATE TRIGGER fail_content BEFORE UPDATE OF blocks_json ON chapters BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        store.save_content(cid, [{'type': 'text', 'data': '正文'}])
    chapter = store.get_chapter(cid)
    assert chapter['status'] == 'pending' and chapter['text'] is None


def test_resume_fills_holes_and_keeps_original_scope(tmp_path):
    store = LibraryStore(tmp_path / 'data')
    info = book_info()
    bid = store.sync_catalog(info)
    chapters = store.chapters(bid)
    store.save_content(chapters[2]['id'], [{'type': 'text', 'data': '已缓存的第三章'}])
    tid = task(store, info, tmp_path / 'output')
    first = FakeDownloader(info, info['chapters'][1]['url'])
    with pytest.raises(ChapterAccessError):
        LibraryService(store, first).run(tid)
    assert store.get_chapter(chapters[0]['id'])['status'] == 'ready'
    assert store.get_chapter(chapters[1]['id'])['status'] == 'error'
    assert store.get_chapter(chapters[1]['id'])['text'] is None
    # The web catalogue grows while the application is closed.
    store.sync_catalog(book_info(count=4))
    reopened = LibraryStore(tmp_path / 'data')
    reopened.recover_tasks()
    assert reopened.get_task(tid)['status'] == 'paused'
    retry = FakeDownloader(book_info(count=4))
    output = LibraryService(reopened, retry).run(tid)
    assert retry.catalog_calls == 0
    assert retry.calls == [info['chapters'][1]['url']]
    assert len(reopened.task_chapters(tid)) == 3
    assert reopened.get_task(tid)['status'] == 'finished'
    assert '已缓存的第三章' in Path(output).read_text(encoding='utf-8')
    assert reopened.chapters(bid)[3]['status'] == 'pending'


@pytest.mark.parametrize('fmt,split', [('txt', False), ('txt', True), ('md', False), ('md', True), ('epub', False)])
def test_offline_export_and_roundtrip(tmp_path, monkeypatch, fmt, split):
    store = LibraryStore(tmp_path / 'data')
    bid = ready_book(store, image=True)
    ids = [c['id'] for c in store.chapters(bid)]
    monkeypatch.setattr('requests.get', lambda *a, **k: pytest.fail('offline export made a network request'))
    output, warning = LibraryExporter(store).export_book(bid, ids, fmt, tmp_path / 'out', split)
    assert warning == ''
    drafts, errors = scan_import([output])
    assert errors == []
    assert len(drafts) == 1 and not drafts[0].needs_single_chapter
    draft = drafts[0]
    assert draft.title == '测试小说' and draft.author == '作者'
    assert '第一行简介' in draft.introduction
    assert len(draft.chapters) == 3
    assert all(len(c['blocks']) == 3 for c in draft.chapters)
    other = LibraryStore(tmp_path / 'imported')
    imported, added = import_draft(other, draft)
    assert added
    assert len(other.chapters(imported)) == 3
    assert import_draft(other, draft) == (imported, False)
    if fmt == 'epub':
        images = list(epub.read_epub(output, options={'ignore_ncx': True}).get_items_of_type(ITEM_IMAGE))
        assert images and images[0].get_content() == PNG
        image_ref = other.chapters(imported)[0]['blocks'][1]['data']
        assert other.asset_bytes(imported, image_ref) == PNG


def test_export_collision_missing_file_and_scope(tmp_path):
    store = LibraryStore(tmp_path / 'data')
    bid = ready_book(store)
    dest = tmp_path / 'out'
    dest.mkdir()
    old = dest / '测试小说.txt'
    old.write_text('用户旧文件', encoding='utf-8')
    exporter = LibraryExporter(store)
    ids = [c['id'] for c in store.chapters(bid)]
    path, _ = exporter.export_book(bid, ids, 'txt', dest)
    assert Path(path) != old and old.read_text(encoding='utf-8') == '用户旧文件'
    full_text = Path(path).read_bytes()
    partial, _ = exporter.export_book(bid, ids[:1], 'txt', dest)
    assert partial != path and Path(path).read_bytes() == full_text
    Path(path).unlink()
    assert exporter.export_book(bid, ids, 'txt', dest)[0] == path
    other = ready_book(store, book_info('2'))
    other_path, _ = exporter.export_book(other, [c['id'] for c in store.chapters(other)], 'txt', dest)
    assert other_path != path


def test_export_failure_keeps_content_and_old_output(tmp_path, monkeypatch):
    store = LibraryStore(tmp_path / 'data')
    info = book_info()
    fake = FakeDownloader(info)
    tid = task(store, info, tmp_path / 'output')
    original_replace = __import__('os').replace
    def failed_replace(src, dst):
        if str(dst).endswith('.txt'):
            raise PermissionError('file in use')
        return original_replace(src, dst)
    monkeypatch.setattr('library_exports.os.replace', failed_replace)
    with pytest.raises(PermissionError):
        LibraryService(store, fake).run(tid)
    assert store.get_task(tid)['stage'] == 'export'
    assert all(c['status'] == 'ready' for c in store.task_chapters(tid))
    assert not list((tmp_path / 'output').glob('.fanqie-export-*'))
    monkeypatch.setattr('library_exports.os.replace', original_replace)
    retry = FakeDownloader(info)
    LibraryService(store, retry).run(tid)
    assert not retry.calls and not retry.image_calls and not retry.catalog_calls


def test_cancel_after_one_chapter_preserves_committed_content(tmp_path):
    store = LibraryStore(tmp_path / 'data')
    info = book_info()
    tid = task(store, info, tmp_path / 'output')
    def control():
        if any(c['status'] == 'ready' for c in store.task_chapters(tid)):
            raise DownloadCancelled()
    with pytest.raises(DownloadCancelled):
        LibraryService(store, FakeDownloader(info)).run(tid, control)
    assert sum(c['status'] == 'ready' for c in store.task_chapters(tid)) == 1
    assert not list((tmp_path / 'output').glob('*.txt'))


@pytest.mark.parametrize('content,error', [
    ('<html><title>验证码</title></html>', VerificationError),
    ('<html><title>书籍</title></html>', ChapterAccessError),
    ('<div class="muye-reader-content"></div>', ChapterFetchError)])
def test_fetch_errors_are_exceptions(monkeypatch, content, error):
    class Response:
        text = content
        def raise_for_status(self):
            pass
    monkeypatch.setattr('requests.get', lambda *a, **k: Response())
    with pytest.raises(error):
        FanqieDownloader().get_chapter_content('https://example.test/chapter')


def test_import_encoding_single_chapter_and_source_unchanged(tmp_path):
    source = tmp_path / '旧小说.txt'
    source.write_bytes('正文没有分章\n也没有标题'.encode('gb18030'))
    original = source.read_bytes()
    drafts, errors = scan_import([source])
    assert not drafts and errors
    drafts, errors = scan_import([source], 'gb18030')
    assert not errors and drafts[0].needs_single_chapter
    store = LibraryStore(tmp_path / 'data')
    with pytest.raises(ValueError):
        import_draft(store, drafts[0])
    bid, _ = import_draft(store, drafts[0], allow_single=True)
    assert store.get_book(bid)['source_url'] is None
    assert '正文没有分章' in store.chapters(bid)[0]['text']
    assert source.read_bytes() == original


def test_import_sparse_sequence_and_bad_placeholder(tmp_path):
    folder = tmp_path / '分章小说'
    folder.mkdir()
    (folder / '002_第二章.txt').write_text('正常正文', encoding='utf-8')
    (folder / '010_第十章.txt').write_text('获取章节出错: timeout', encoding='utf-8')
    drafts, errors = scan_import([folder])
    assert not errors and drafts[0].warnings
    store = LibraryStore(tmp_path / 'data')
    bid, _ = import_draft(store, drafts[0])
    chapters = store.chapters(bid)
    assert [c['ordinal'] for c in chapters] == [1, 9]
    assert chapters[1]['status'] == 'error' and chapters[1]['text'] is None


def test_atomic_import_rollback(tmp_path):
    source = tmp_path / 'book.txt'
    source.write_text('=== 第一章 ===\n正文一\n=== 第二章 ===\n正文二', encoding='utf-8')
    drafts, _ = scan_import([source])
    store = LibraryStore(tmp_path / 'data')
    with store.transaction() as conn:
        conn.execute("CREATE TRIGGER reject_second BEFORE INSERT ON chapters WHEN NEW.ordinal=1 BEGIN SELECT RAISE(ABORT, 'full'); END")
    with pytest.raises(sqlite3.IntegrityError):
        import_draft(store, drafts[0])
    assert store.list_books() == []
    with store.transaction() as conn:
        conn.execute('DROP TRIGGER reject_second')
    assert import_draft(store, drafts[0])[1]


def test_corrupt_or_newer_database_is_not_overwritten(tmp_path):
    path = tmp_path / 'library.sqlite3'
    path.write_bytes(b'not a sqlite database')
    with pytest.raises(sqlite3.DatabaseError):
        LibraryStore(tmp_path)
    assert path.read_bytes() == b'not a sqlite database'
    path.unlink()
    store = LibraryStore(tmp_path)
    bid = ready_book(store)
    with store.transaction() as conn:
        conn.execute('PRAGMA user_version=99')
    with pytest.raises(RuntimeError):
        LibraryStore(tmp_path)
    assert store.get_book(bid)


def test_migration_backup_and_rollback(tmp_path):
    store = LibraryStore(tmp_path)
    bid = ready_book(store)
    class BrokenMigration(LibraryStore):
        VERSION = 2
        MIGRATIONS = {2: 'CREATE TABLE added(id); INVALID SQL;'}
    with pytest.raises(sqlite3.OperationalError):
        BrokenMigration(tmp_path)
    assert list(tmp_path.glob('*.backup.sqlite3'))
    with store.transaction() as conn:
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 1
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='added'").fetchone()
    assert store.get_book(bid)


def test_history_deletion_retains_library(tmp_path):
    store = LibraryStore(tmp_path / 'data')
    info = book_info()
    tid = task(store, info, tmp_path / 'output')
    path = LibraryService(store, FakeDownloader(info)).run(tid)
    bid = store.get_task(tid)['book_id']
    store.delete_task(tid)
    assert len(store.chapters(bid)) == 3 and Path(path).exists()
    store.delete_book(bid)
    assert store.chapters(bid) == [] and Path(path).exists()


def test_platform_ids_ignore_url_decorations(tmp_path):
    store = LibraryStore(tmp_path)
    info = book_info()
    bid = ready_book(store, info)
    ids = [c['id'] for c in store.chapters(bid)]
    info['source_url'] = 'http://www.fanqienovel.com/page/1/?from=old#top'
    info['chapters'][0]['url'] += '?tracking=1'
    assert store.sync_catalog(info) == bid
    assert store.get_book(bid)['source_id'] == '1'
    assert [c['id'] for c in store.chapters(bid)] == ids


def test_concurrent_chapter_commits_and_shared_images(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = LibraryStore(tmp_path)
    bid = store.sync_catalog(book_info(count=16))
    chapters = store.chapters(bid)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda c: store.save_content(c['id'], [{'type': 'text', 'data': c['title']}]), chapters))
    assert all(c['status'] == 'ready' and c['text'] == c['title'] for c in store.chapters(bid))
    other = store.sync_catalog(book_info('2', count=1))
    store.save_asset(bid, 'https://example.test/1.png', PNG)
    store.save_asset(other, 'https://example.test/2.png', PNG)
    store.delete_book(bid)
    assert store.asset_bytes(other, 'https://example.test/2.png') == PNG


def test_selected_range_and_limit_do_not_download_other_chapters(tmp_path):
    store = LibraryStore(tmp_path / 'data')
    info = book_info(count=5)
    fake = FakeDownloader(info)
    tid = task(store, info, tmp_path / 'out', chapter_indices=[1, 3])
    LibraryService(store, fake).run(tid)
    assert fake.calls == [info['chapters'][i]['url'] for i in [1, 3]]
    limited = task(store, info, tmp_path / 'out', chapter_limit=2)
    second = FakeDownloader(info)
    LibraryService(store, second).run(limited)
    assert second.calls == [info['chapters'][0]['url']]
    assert len(store.task_chapters(limited)) == 2


def test_finished_task_cannot_be_demoted_by_late_shutdown(tmp_path):
    store = LibraryStore(tmp_path)
    tid = task(store, book_info(), tmp_path / 'out')
    store.update_task(tid, status='finished', stage='done')
    store.update_task(tid, status='paused')
    assert store.get_task(tid)['status'] == 'finished'


def test_missing_cached_images_are_reported_offline(tmp_path, monkeypatch):
    store = LibraryStore(tmp_path / 'data')
    bid = ready_book(store, image=True)
    store.asset_path(store.get_asset(bid, 'https://example.test/image.png')['path']).unlink()
    monkeypatch.setattr('requests.get', lambda *a, **k: pytest.fail('unexpected network'))
    _, warning = LibraryExporter(store).export_book(bid, [c['id'] for c in store.chapters(bid)], 'epub', tmp_path / 'out')
    assert '1' in warning and '图片' in warning
