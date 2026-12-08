"""Offline release smoke test, usable from both source and a frozen executable."""
import json
import tempfile
from pathlib import Path


def run_smoke(output_directory):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont, QFontDatabase
    from downloader import FanqieDownloader
    from library_store import LibraryStore
    from library_exports import LibraryExporter
    from library_import import scan_import, import_draft
    from library_tasks import DownloadManager
    from library_ui import LibraryWindow, ImportPreviewDialog, ExportOptionsDialog

    output = Path(output_directory).resolve()
    output.mkdir(parents=True, exist_ok=True)
    # The offscreen Qt plugin on Windows does not load the system font database.
    # Load a local CJK font for readable screenshots; the regular GUI uses its
    # platform font selection as usual.
    import os
    if os.environ.get('QT_QPA_PLATFORM') == 'offscreen' and os.name == 'nt':
        font_path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts/msyh.ttc'
        if font_path.is_file():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                QApplication.instance().setFont(QFont(families[0], 10))
    with tempfile.TemporaryDirectory(prefix='fanqie-library-smoke-') as temporary:
        store = LibraryStore(Path(temporary) / 'library')
        info = dict(source_url='https://fanqienovel.com/page/smoke', title='山海来信', author='林间客',
                    introduction='一封寄错地址的信，让两个素未谋面的人开始了一场穿过山与海的旅行。\n这是用于界面验证的虚构样本，不会访问网络。',
                    chapters=[dict(title=['第1章 风从山里来', '第2章 旧日来信', '第3章 向海而行'][i], url='https://fanqienovel.com/reader/smoke-%d' % i)
                              for i in range(3)])
        bid = store.sync_catalog(info)
        chapters = store.chapters(bid)
        for chapter in chapters[:2]:
            store.save_content(chapter['id'], [{'type': 'text', 'data': '清晨的山城还没有醒来，风已经穿过窄巷，轻轻推开了书店半掩的门。'},
                                              {'type': 'text', 'data': '林舟在门前发现了一封信。信封上没有寄件人的名字，只有一行熟悉的字：等春天到了，一起去看海吧。'},
                                              {'type': 'text', 'data': '他把信翻过来，又读了一遍。远处传来第一班列车的汽笛声，晨光沿着屋檐落下来。'},
                                              {'type': 'text', 'data': '“今天要出远门吗？”隔壁的老人问。'},
                                              {'type': 'text', 'data': '林舟抬起头，笑了笑：“也许吧。我想先找到写信的人。”'}])
        store.chapter_error(chapters[2]['id'], '演示：网络中断，等待重试')
        ids = [c['id'] for c in chapters[:2]]
        formats = []
        draft = None
        for fmt, split in [('txt', False), ('md', True), ('epub', False)]:
            path, warning = LibraryExporter(store).export_book(bid, ids, fmt, Path(temporary) / 'exports', split)
            drafts, errors = scan_import([path])
            assert not errors and len(drafts) == 1 and len(drafts[0].chapters) == 2, errors
            formats.append(fmt)
            draft = drafts[0]
        imported, added = import_draft(store, draft)
        assert added and import_draft(store, draft) == (imported, False)
        for n, title, author in [(1, '长街微光', '青禾'), (2, '山野手记', '南枝')]:
            sample = dict(source_url='https://fanqienovel.com/page/demo-%d' % n, title=title, author=author,
                          introduction='用于书架界面验证的虚构样本。',
                          chapters=[dict(title='第1章 出发', url='https://fanqienovel.com/reader/demo-%d' % n)])
            sample_id = store.sync_catalog(sample)
            store.save_content(store.chapters(sample_id)[0]['id'], [{'type': 'text', 'data': '雨停了，远山浮现在云雾之间。'}])
        manager = DownloadManager(FanqieDownloader(store=store), store)
        window = LibraryWindow(store, manager)
        window.resize(1280, 820)
        window.show()
        app = QApplication.instance()
        app.processEvents()
        # Select the network sample, which includes a recoverable missing chapter.
        for index in range(window.books.count()):
            if window.books.item(index).data(Qt.UserRole) == bid:
                window.books.setCurrentRow(index)
        window.chapters.setCurrentRow(0)
        app.processEvents()
        assert window.grab().save(str(output / 'library-preview.png'))
        window.resize(960, 600)
        app.processEvents()
        assert window.grab().save(str(output / 'library-compact.png'))
        window.resize(1280, 820)
        window.select_completed()
        options = ExportOptionsDialog(window)
        options.show()
        app.processEvents()
        assert options.grab().save(str(output / 'export-preview.png'))
        options.close()
        preview = ImportPreviewDialog([draft], [], store)
        preview.show()
        app.processEvents()
        assert preview.grab().save(str(output / 'import-preview.png'))
        preview.close()
        window.chapters.setCurrentRow(2)
        app.processEvents()
        assert window.grab().save(str(output / 'library-error.png'))
        window.search.setText('没有匹配的书籍')
        window.refresh()
        app.processEvents()
        assert window.grab().save(str(output / 'library-empty.png'))
        window.close()
        manager.stop_all()
        manager.queue_timer.stop()
        result = dict(ok=True, formats=formats, chapters=len(chapters), duplicate_import_skipped=True,
                      database_version=store.VERSION, network_requests=0)
        (output / 'smoke-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        return result
