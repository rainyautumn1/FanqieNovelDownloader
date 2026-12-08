import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import time
from pathlib import Path
import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt

from library_store import LibraryStore
from library_tasks import DownloadManager
from library_ui import LibraryWindow, ImportPreviewDialog
from library_import import scan_import
from test_library import FakeDownloader, book_info, ready_book, task


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def wait_until(app, condition, seconds=8):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert condition(), 'background task did not reach the expected state'


def stop(app, manager):
    manager.stop_all()
    wait_until(app, manager.is_idle)
    manager.queue_timer.stop()


def test_queue_finishes_and_restores_without_redownload(app, tmp_path):
    store = LibraryStore(tmp_path / 'data')
    fake = FakeDownloader(book_info())
    manager = DownloadManager(fake, store)
    finished = []
    manager.task_finished.connect(lambda *args: finished.append(args))
    tid = manager.add_single_task(fake.info['source_url'], str(tmp_path / 'out'), 'txt', delay=0)
    manager.process_queue()
    wait_until(app, lambda: finished and manager.is_idle())
    assert len(fake.calls) == 3
    stop(app, manager)
    assert store.get_task(tid)['status'] == 'finished'
    restored_fake = FakeDownloader(fake.info)
    restored = DownloadManager(restored_fake, LibraryStore(tmp_path / 'data'))
    records = []
    restored.task_finished.connect(lambda *args: records.append(args))
    restored.restore_ui()
    assert len(records) == 1 and records[0][0] == tid
    restored.process_queue()
    assert restored_fake.calls == []
    assert restored.delete_finished_record(tid)
    assert len(store.list_books()) == 1
    stop(app, restored)


def test_pause_close_resume_only_remaining_chapters(app, tmp_path):
    import threading
    store = LibraryStore(tmp_path / 'data')
    fake = FakeDownloader(book_info())
    gate = threading.Event()
    entered = threading.Event()
    original = fake.get_chapter_content
    def slow(url):
        if url.endswith('_1'):
            entered.set()
            gate.wait(5)
        return original(url)
    fake.get_chapter_content = slow
    manager = DownloadManager(fake, store)
    tid = manager.add_single_task(fake.info['source_url'], str(tmp_path / 'out'), 'txt', delay=0)
    manager.process_queue()
    wait_until(app, entered.is_set)
    manager.stop_all()
    assert not manager.is_idle()
    gate.set()
    wait_until(app, manager.is_idle)
    manager.queue_timer.stop()
    assert store.get_task(tid)['status'] == 'paused'
    assert sum(c['status'] == 'ready' for c in store.task_chapters(tid)) == 1
    retry_fake = FakeDownloader(book_info())
    retry = DownloadManager(retry_fake, store)
    retry.process_queue()
    assert not retry_fake.calls
    retry.start_task(tid)
    wait_until(app, lambda: store.get_task(tid)['status'] == 'finished' and retry.is_idle())
    assert retry_fake.calls == [c['url'] for c in retry_fake.info['chapters'][1:]]
    stop(app, retry)


def test_verification_can_resume(app, tmp_path):
    from downloader import VerificationError
    fake = FakeDownloader(book_info(count=1))
    original = fake.get_chapter_content
    verified = False
    def guarded(url):
        if not verified:
            raise VerificationError('验证码')
        return original(url)
    fake.get_chapter_content = guarded
    store = LibraryStore(tmp_path / 'data')
    manager = DownloadManager(fake, store)
    tid = manager.add_single_task(fake.info['source_url'], str(tmp_path / 'out'), 'txt', delay=0)
    manager.process_queue()
    wait_until(app, lambda: manager.verification_active)
    assert store.task_chapters(tid)[0]['status'] == 'verifying'
    verified = True
    manager.resolve_verification()
    wait_until(app, lambda: store.get_task(tid)['status'] == 'finished' and manager.is_idle())
    stop(app, manager)


def test_library_preview_and_export_selection(app, tmp_path):
    store = LibraryStore(tmp_path / 'data')
    ready_book(store)
    manager = DownloadManager(FakeDownloader(book_info()), store)
    window = LibraryWindow(store, manager)
    window.show()
    app.processEvents()
    assert window.books.count() == 1 and window.chapters.count() == 3
    window.select_completed()
    assert len(window.chapters.selectedItems()) == 3
    window.chapters.setCurrentRow(0)
    assert '你好' in window.preview.toPlainText()
    window.search.setText('不存在')
    window.refresh()
    assert window.books.count() == 0
    window.search.setText('作者')
    window.refresh()
    assert window.books.count() == 1
    window.close()
    stop(app, manager)


def test_import_preview_requires_single_chapter_opt_in(app, tmp_path):
    path = tmp_path / 'plain.txt'
    path.write_text('没有章节标记的正文', encoding='utf-8')
    drafts, errors = scan_import([path])
    dialog = ImportPreviewDialog(drafts, errors, LibraryStore(tmp_path / 'data'))
    dialog.books.item(0).setCheckState(Qt.Checked)
    from PySide6.QtWidgets import QDialogButtonBox
    assert not dialog.buttons.button(QDialogButtonBox.Ok).isEnabled()
    dialog.allow_single.setChecked(True)
    assert dialog.buttons.button(QDialogButtonBox.Ok).isEnabled()
    dialog.close()


def test_library_filters_selection_and_reader_survive_refresh(app, tmp_path):
    store = LibraryStore(tmp_path / 'data')
    bid = store.sync_catalog(book_info())
    chapters = store.chapters(bid)
    for chapter in chapters[:2]:
        store.save_content(chapter['id'], [dict(type='text', data='用于预览的正文')])
    store.chapter_error(chapters[-1]['id'], '连接中断')
    manager = DownloadManager(FakeDownloader(book_info()), store)
    window = LibraryWindow(store, manager)
    window.show()
    app.processEvents()
    window.chapters.setCurrentRow(0)
    window.select_completed()
    assert len(window.chapters.selectedItems()) == 2 and window.export.isEnabled()
    before = window.preview.toPlainText()
    window.refresh()
    assert len(window.chapters.selectedItems()) == 2
    assert window.preview.toPlainText() == before
    window.chapters.setCurrentRow(2)
    assert not window.export.isEnabled()
    window.filter.setCurrentIndex(1)
    assert window.books.count() == 1
    window.filter.setCurrentIndex(2)
    assert window.books.count() == 0 and not window.export.isEnabled()
    assert not window.delete.isEnabled() and not window.resume.isEnabled()
    window.filter.setCurrentIndex(0)
    assert window.books.count() == 1
    window.close()
    stop(app, manager)


def test_export_epub_clears_split_and_import_markup_is_literal(app, tmp_path):
    from library_ui import ExportOptionsDialog
    from library_import import ImportDraft
    dialog = ExportOptionsDialog()
    dialog.split.setChecked(True)
    dialog.format.setCurrentText('epub')
    assert not dialog.split.isChecked() and not dialog.split.isEnabled()
    dialog.format.setCurrentText('md')
    assert dialog.split.isEnabled()
    dialog.close()
    draft = ImportDraft(path='sample.txt', title='<b>书名</b>',
                        chapters=[dict(title='第一章', ordinal=0, blocks=[dict(type='text', data='<img src="remote">原文')])])
    preview = ImportPreviewDialog([draft], [], LibraryStore(tmp_path / 'data'))
    assert '<b>书名</b>' in preview.details.toPlainText()
    assert '<img src="remote">原文' in preview.details.toPlainText()
    preview.show()
    app.processEvents()
    from PySide6.QtTest import QTest
    point = preview.books.visualItemRect(preview.books.item(0)).center()
    QTest.mouseClick(preview.books.viewport(), Qt.LeftButton, pos=point)
    assert not preview.selected()
    QTest.mouseClick(preview.books.viewport(), Qt.LeftButton, pos=point)
    assert len(preview.selected()) == 1
    QTest.keyClick(preview.books, Qt.Key_Space)
    assert not preview.selected()
    preview.close()
