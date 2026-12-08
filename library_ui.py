"""Native desktop library and reviewable legacy import."""
from pathlib import Path
from PySide6.QtCore import Qt, QThread, Signal, QTimer, QUrl, QItemSelectionModel
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QWidget, QDialog, QVBoxLayout, QHBoxLayout, QSplitter, QListWidget,
    QListWidgetItem, QTextEdit, QLineEdit, QPushButton, QLabel, QFileDialog,
    QMessageBox, QComboBox, QCheckBox, QDialogButtonBox, QAbstractItemView,
    QFrame,
)
from library_import import scan_import, import_draft
from library_style import STYLE, label, cached_cover, set_reading_text, import_details, LibraryComboBox, ImportBookDelegate
from library_panels import setup_library


STATUS = {'pending': '未下载', 'ready': '已下载', 'error': '失败', 'verifying': '待验证'}


class LibraryJob(QThread):
    result = Signal(object)
    error = Signal(str)

    def __init__(self, function, parent=None):
        super().__init__(parent)
        self.function = function

    def run(self):
        try:
            self.result.emit(self.function())
        except Exception as exc:
            self.error.emit(str(exc))


class ImportPreviewDialog(QDialog):
    def __init__(self, drafts, errors, store, parent=None):
        super().__init__(parent)
        self.setWindowTitle('导入书籍')
        self.setStyleSheet(STYLE)
        self.resize(980, 700)
        self.setMinimumSize(760, 560)
        self.drafts = drafts
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 22)
        layout.setSpacing(14)
        layout.addWidget(label('把故事放进书库', 'pageTitle'))
        layout.addWidget(label('确认书籍与章节顺序后导入。原文件会保留，重复内容自动跳过。'))
        splitter = QSplitter()
        splitter.setHandleWidth(14)
        splitter.setChildrenCollapsible(False)
        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 16, 12, 12)
        side.addWidget(label('发现 %d 本书籍' % len(drafts), 'sectionTitle'))
        self.books = QListWidget()
        self.books.setItemDelegate(ImportBookDelegate(self.books))
        self.books.setMouseTracking(True)
        self.books.setMinimumWidth(220)
        self.books.setWordWrap(True)
        side.addWidget(self.books)
        card = QFrame()
        card.setObjectName('reader')
        body = QVBoxLayout(card)
        body.setContentsMargins(24, 12, 24, 12)
        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.details.document().setDocumentMargin(0)
        body.addWidget(self.details)
        splitter.addWidget(sidebar)
        splitter.addWidget(card)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        splitter.setSizes([300, 600])
        self.allow_single = QCheckBox('无法分章的文件，按单章导入')
        self.allow_single.setVisible(any(d.needs_single_chapter for d in drafts))
        layout.addWidget(self.allow_single)
        if errors:
            error_view = QTextEdit()
            error_view.setReadOnly(True)
            error_view.setMaximumHeight(100)
            error_view.setPlainText('有 %d 个文件无法解析，请检查后重新导入：\n' % len(errors) + '\n'.join(errors))
            error_view.setStyleSheet('QTextEdit { background: #fff1e8; color: #944830; border-radius: 7px; padding: 10px; }')
            layout.addWidget(error_view)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText('确认导入')
        self.buttons.button(QDialogButtonBox.Ok).setObjectName('primary')
        self.buttons.button(QDialogButtonBox.Cancel).setText('取消')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        footer = QHBoxLayout()
        self.selection_info = label()
        footer.addWidget(self.selection_info)
        footer.addStretch()
        footer.addWidget(self.buttons)
        layout.addLayout(footer)
        for draft in drafts:
            duplicate = store.find_source('local', draft.fingerprint) is not None
            item = QListWidgetItem('%s\n%d 章 · %s' % (draft.title, len(draft.chapters), '已在书库中' if duplicate else '需要确认分章' if draft.needs_single_chapter else '可导入'))
            item.setToolTip(draft.title)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked if duplicate or draft.needs_single_chapter else Qt.Checked)
            self.books.addItem(item)
        self.books.currentRowChanged.connect(self.show_draft)
        self.books.itemChanged.connect(self.update_validity)
        self.allow_single.toggled.connect(self.update_validity)
        if drafts:
            self.books.setCurrentRow(0)
        self.update_validity()

    def selected(self):
        return [d for i, d in enumerate(self.drafts) if self.books.item(i).checkState() == Qt.Checked]

    def update_validity(self, *_):
        selected = self.selected()
        valid = selected and (self.allow_single.isChecked() or not any(d.needs_single_chapter for d in selected))
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(bool(valid))
        self.selection_info.setText('已选择 %d 本 · %d 章' % (len(selected), sum(len(d.chapters) for d in selected)))
        self.buttons.button(QDialogButtonBox.Ok).setText('导入 %d 本书籍' % len(selected) if selected else '选择书籍后导入')

    def show_draft(self, index):
        if index < 0:
            return
        self.details.setHtml(import_details(self.drafts[index]))


class ExportOptionsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('导出所选章节')
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 24)
        layout.setSpacing(16)
        layout.addWidget(label('带走你的故事', 'pageTitle'))
        layout.addWidget(label('从已保存的正文生成文件，离线也能导出。'))
        if parent and hasattr(parent, 'selected_book'):
            book = parent.selected_book()
            if book:
                summary = label('《%s》 · 已选 %d 章' % (book['title'], len(parent.chapters.selectedItems())), 'sectionTitle')
                summary.setWordWrap(True)
                layout.addWidget(summary)
        self.format = LibraryComboBox()
        self.format.addItems(['txt', 'epub', 'md'])
        self.split = QCheckBox('分章保存（TXT / Markdown）')
        layout.addWidget(label('文件格式', 'sectionTitle'))
        layout.addWidget(self.format)
        self.format_hint = label()
        self.format_hint.setWordWrap(True)
        layout.addWidget(self.format_hint)
        layout.addWidget(self.split)
        self.format.currentTextChanged.connect(self.update_format)
        self.update_format()
        layout.addSpacing(8)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText('选择保存位置')
        buttons.button(QDialogButtonBox.Ok).setObjectName('primary')
        buttons.button(QDialogButtonBox.Cancel).setText('取消')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_format(self, *_):
        value = self.format.currentText()
        self.split.setEnabled(value != 'epub')
        if value == 'epub':
            self.split.setChecked(False)
        self.format_hint.setText({'txt': 'TXT 纯文本 · 兼容常见阅读器，文件轻巧。',
                                  'epub': 'EPUB 电子书 · 保留目录与已缓存的图片。',
                                  'md': 'Markdown · 保留标题结构，方便编辑整理。'}[value])


class LibraryWindow(QWidget):
    def __init__(self, store, manager, parent=None):
        super().__init__(parent, Qt.Window)
        self.store, self.manager = store, manager
        self._jobs = []
        setup_library(self)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self.refresh)
        manager.library_changed.connect(lambda: self._refresh_timer.start(250))
        self.search.textChanged.connect(lambda: self._refresh_timer.start(200))
        self.filter.currentIndexChanged.connect(self.refresh)
        self.books.currentItemChanged.connect(self.show_book)
        self.chapters.currentItemChanged.connect(self.show_chapter)
        self.chapters.itemSelectionChanged.connect(self.update_selection)
        self.import_files.triggered.connect(self.choose_files)
        self.import_folder.triggered.connect(self.choose_folder)
        self.select_ready.clicked.connect(self.select_completed)
        self.export.clicked.connect(self.export_selected)
        self.resume.clicked.connect(self.resume_book)
        self.delete.triggered.connect(self.delete_book)
        self.open_data.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(store.root))))
        self.refresh()

    def is_idle(self):
        return not any(job.isRunning() for job in self._jobs)

    def selected_book(self):
        item = self.books.currentItem()
        return self.store.get_book(item.data(Qt.UserRole)) if item else None

    def refresh(self):
        current = self.books.currentItem()
        book_id = current.data(Qt.UserRole) if current else None
        selected_ids = {i.data(Qt.UserRole) for i in self.chapters.selectedItems()}
        chapter_item = self.chapters.currentItem()
        chapter_id = chapter_item.data(Qt.UserRole) if chapter_item else None
        scroll = self.preview.verticalScrollBar().value()
        book_scroll = self.books.verticalScrollBar().value()
        chapter_scroll = self.chapters.verticalScrollBar().value()
        self.books.blockSignals(True)
        self.books.clear()
        chosen = None
        books = self.store.list_books(self.search.text())
        if self.filter.currentIndex() == 1:
            books = [b for b in books if b['ready'] < b['total']]
        elif self.filter.currentIndex() == 2:
            books = [b for b in books if b['source'] == 'local']
        self.library_count.setText('%d 本书籍 · %d 章已保存' % (len(books), sum(b['ready'] for b in books)))
        self.book_stack.setCurrentIndex(0 if books else 1)
        self.book_empty.setText('没有找到匹配的书籍\n\n试试其他书名、作者或筛选条件。' if self.search.text() or self.filter.currentIndex()
                                else '还没有书籍\n\n下载或导入后，故事会留在这里。')
        for book in books:
            item = QListWidgetItem('%s\n%s · %d / %d 章 · %s' % (
                book['title'], book['author'], book['ready'], book['total'],
                '本地导入' if book['source'] == 'local' else '网络书籍'))
            item.setData(Qt.UserRole, book['id'])
            item.setData(Qt.UserRole + 2, dict(book, cover_path=cached_cover(self.store, book)))
            item.setToolTip('%s\n%s · %d / %d 章已下载' % (book['title'], book['author'], book['ready'], book['total']))
            self.books.addItem(item)
            if book['id'] == book_id:
                chosen = item
        self.books.setCurrentItem(chosen or self.books.item(0))
        self.books.blockSignals(False)
        self.show_book()
        self.chapters.blockSignals(True)
        current_chapter = None
        for i in range(self.chapters.count()):
            item = self.chapters.item(i)
            if item.data(Qt.UserRole) in selected_ids:
                item.setSelected(True)
            if item.data(Qt.UserRole) == chapter_id:
                current_chapter = item
        if current_chapter:
            self.chapters.setCurrentItem(current_chapter, QItemSelectionModel.NoUpdate)
        self.chapters.blockSignals(False)
        if current_chapter:
            self.show_chapter(current_chapter)
            self.preview.verticalScrollBar().setValue(scroll)
        if chosen:
            self.books.verticalScrollBar().setValue(book_scroll)
            self.chapters.verticalScrollBar().setValue(chapter_scroll)
        self.update_selection()

    def show_book(self, *_):
        self.chapters.blockSignals(True)
        self.chapters.clear()
        self.preview.clear()
        book = self.selected_book()
        for button in (self.select_ready, self.delete):
            button.setEnabled(book is not None)
        self.resume.setEnabled(bool(book and book['source_url']))
        self.cover.clear()
        if not book:
            self.book_title.setText('每一本，都在这里')
            self.book_author.setText('选择书籍，查看正文与下载进度')
            self.book_progress.setText('下载或导入一本书，开始整理你的书库')
            self.progress_bar.setValue(0)
            self.chapter_count.clear()
            self.reader_title.setText('故事，随时翻开')
            self.reader_meta.setText('你的书籍与章节，会一直保存在本机')
            self.reader_badge.setText('本地书库')
            self.reader_badge.setStyleSheet('')
            self.info.setText('通过右上角“导入书籍”，添加已有的 TXT、EPUB 或 Markdown。')
            self.chapters.blockSignals(False)
            self.update_selection()
            return
        chapters = self.store.chapters(book['id'], include_content=False)
        ready = sum(c['status'] == 'ready' for c in chapters)
        self.book_title.setText(book['title'])
        self.book_author.setText('%s  /  %s' % (book['author'] or '作者未知', '本地导入' if book['source'] == 'local' else '番茄小说'))
        self.book_progress.setText('%d / %d 章已下载%s' % (ready, len(chapters), ' · 可离线阅读' if ready == len(chapters) else ' · 还有 %d 章待补齐' % (len(chapters) - ready)))
        self.progress_bar.setValue(round(ready * 100 / len(chapters)) if chapters else 0)
        self.chapter_count.setText('%d 章' % len(chapters))
        self.resume.setText('检查更新' if ready == len(chapters) else '继续下载')
        self.resume.setToolTip('本地导入的书籍没有网络来源，无需继续下载' if not book['source_url'] else '恢复原有任务，或检查更新并补齐缺章')
        cover = QPixmap(cached_cover(self.store, book))
        if not cover.isNull():
            self.cover.setPixmap(cover.scaled(self.cover.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.cover.setText('\n'.join(book['title'][:2]))
        for chapter in chapters:
            item = QListWidgetItem('%d. %s [%s]' % (chapter['ordinal'] + 1, chapter['title'], STATUS.get(chapter['status'], chapter['status'])))
            item.setData(Qt.UserRole, chapter['id'])
            item.setData(Qt.UserRole + 1, chapter['status'])
            item.setData(Qt.UserRole + 2, dict(chapter))
            item.setToolTip(chapter['title'] + '\n' + (chapter['error'] or STATUS.get(chapter['status'], chapter['status'])))
            self.chapters.addItem(item)
        self.reader_title.setText('关于这本书')
        self.reader_meta.setText(book['title'])
        self.reader_badge.setText('内容简介')
        self.reader_badge.setStyleSheet('')
        set_reading_text(self.preview, book['introduction'] or '这本书暂时没有简介。选择左侧章节即可预览正文。')
        self.info.setText('本地导入 · 正文可离线阅读与导出' if not book['source_url'] else '选择章节预览正文；按住 Ctrl / Shift 可多选导出。')
        self.chapters.blockSignals(False)
        self.update_selection()

    def show_chapter(self, current, *_):
        if current:
            chapter = self.store.get_chapter(current.data(Qt.UserRole))
            self.reader_title.setText(chapter['title'])
            self.reader_badge.setText('已保存到本地' if chapter['status'] == 'ready' else STATUS.get(chapter['status'], chapter['status']))
            self.reader_badge.setStyleSheet('' if chapter['status'] == 'ready' else 'background: #f9ebe3; color: #974b35;')
            self.reader_meta.setText('第 %d / %d 章 · %s' % (self.chapters.row(current) + 1, self.chapters.count(),
                                     '%d 字' % len(chapter['text']) if chapter['status'] == 'ready' else '正文尚未保存'))
            set_reading_text(self.preview, chapter['text'] or chapter['error'] or '这一章还没有下载。点击“继续下载”补齐正文。')
            self.info.setText('正文预览 · 可选择文字复制' if chapter['status'] == 'ready' else '已下载的章节会保留，继续下载时只补齐缺失部分。')

    def update_selection(self):
        selected = self.chapters.selectedItems()
        ready = sum(i.data(Qt.UserRole + 1) == 'ready' for i in selected)
        self.selection_count.setText('已选 %d 章%s' % (len(selected), ' · %d 章未下载' % (len(selected) - ready) if ready != len(selected) else '') if selected else '按 Ctrl / Shift 可多选')
        self.export.setEnabled(bool(selected) and ready == len(selected))
        self.export.setText('导出 %d 章' % len(selected) if selected else '导出所选章节')
        self.export.setToolTip('请先选择已下载的章节' if not selected or ready != len(selected) else '从本地正文生成 TXT、EPUB 或 Markdown')

    def select_completed(self):
        self.chapters.blockSignals(True)
        for i in range(self.chapters.count()):
            item = self.chapters.item(i)
            item.setSelected(item.data(Qt.UserRole + 1) == 'ready')
        self.chapters.blockSignals(False)
        self.update_selection()

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, '选择以前下载的小说', '', '小说文件 (*.txt *.md *.epub)')
        if paths:
            self.scan(paths)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, '选择下载目录或分章目录')
        if path:
            self.scan([path])

    def _job(self, function, callback):
        job = LibraryJob(function, self)
        self._jobs.append(job)
        self.import_files.setEnabled(False)
        self.import_folder.setEnabled(False)
        self.import_button.setEnabled(False)
        job.result.connect(callback)
        job.error.connect(self.show_error)
        job.finished.connect(self._job_finished)
        job.start()

    def _job_finished(self):
        job = self.sender()
        if job in self._jobs:
            self._jobs.remove(job)
            job.deleteLater()
        if self.is_idle():
            self.import_files.setEnabled(True)
            self.import_folder.setEnabled(True)
            self.import_button.setEnabled(True)

    def scan(self, paths):
        self.status.setText('正在扫描和解析文件…')
        encoding = 'utf-8-sig' if self.encoding.currentIndex() == 0 else 'gb18030'
        self._job(lambda: scan_import(paths, encoding), self.review_import)

    def review_import(self, result):
        drafts, errors = result
        self.status.setText('扫描完成：%d 本可预览，%d 个文件无法解析' % (len(drafts), len(errors)))
        dialog = ImportPreviewDialog(drafts, errors, self.store, self)
        if dialog.exec() == QDialog.Accepted:
            selected, allow_single = dialog.selected(), dialog.allow_single.isChecked()
            def commit():
                count, skipped, failures = 0, 0, []
                for draft in selected:
                    try:
                        _, added = import_draft(self.store, draft, allow_single)
                        count += int(added)
                        skipped += int(not added)
                    except Exception as exc:
                        failures.append(draft.title + '：' + str(exc))
                return count, skipped, failures
            self.status.setText('正在导入，原文件将保留…')
            self._job(commit, self.import_complete)

    def import_complete(self, result):
        count, skipped, failures = result
        self.status.setText('导入完成：%d 本新增，%d 本重复跳过' % (count, skipped))
        if failures:
            self.show_error('\n'.join(failures))
        self.refresh()

    def export_selected(self):
        book = self.selected_book()
        selected = [self.chapters.item(i).data(Qt.UserRole) for i in range(self.chapters.count()) if self.chapters.item(i).isSelected()]
        if not book or not selected:
            return self.show_error('请选择需要导出的章节，也可以点击“选择所有已完成章节”')
        if any(self.store.get_chapter(cid)['status'] != 'ready' for cid in selected):
            return self.show_error('所选章节尚未全部完成，请先下载或仅选择已完成章节')
        dialog = ExportOptionsDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        directory = QFileDialog.getExistingDirectory(self, '选择导出文件夹')
        if directory:
            try:
                self.manager.add_export_task(book['id'], selected, dialog.format.currentText(), directory, dialog.split.isChecked())
                self.status.setText('已加入导出队列，可在下载管理中查看进度')
            except Exception as exc:
                self.show_error(str(exc))

    def resume_book(self):
        book = self.selected_book()
        if not book or not book['source_url']:
            return
        for task in self.manager.tasks:
            if task.book_id == book['id'] and task.type == 'single' and task.status in ('paused', 'error', 'waiting', 'running', 'verifying'):
                self.manager.start_task(task.id)
                self.status.setText('已恢复本书原有下载任务')
                return
        dialog = ExportOptionsDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        directory = QFileDialog.getExistingDirectory(self, '下载完成后导出到')
        if directory:
            self.manager.add_single_task(book['source_url'], directory, dialog.format.currentText(),
                                         split_files=dialog.split.isChecked(), title=book['title'])
            self.status.setText('已加入队列，将刷新目录并补齐缺失章节')

    def delete_book(self):
        book = self.selected_book()
        if not book:
            return
        message = '删除《%s》的书库正文、缓存图片和任务记录？\n原始导入文件和已导出的文件保留。' % book['title']
        if QMessageBox.question(self, '删除书籍', message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            try:
                self.manager.delete_book(book['id'])
                self.refresh()
            except Exception as exc:
                self.show_error(str(exc))

    def show_error(self, message):
        QMessageBox.warning(self, '本地书库', message)
