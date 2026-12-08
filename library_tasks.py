"""Qt scheduler backed by the local library."""
import os
from PySide6.QtCore import QObject, Signal, QTimer, Slot
from library_store import LibraryStore, source_identity
from workers import DownloadWorker, RankParserWorker


class DownloadTask:
    def __init__(self, row):
        self.worker = None
        self.refresh(row)

    def refresh(self, row):
        self.id, self.type, self.book_id = row['id'], row['kind'], row['book_id']
        self.kwargs, self.status, self.title = row['options'], row['status'], row['title']
        self.cover_url, self.filepath = row['cover_url'], row['filepath']
        self.progress, self.status_msg = (row['current'], row['total']), row['message']


class DownloadManager(QObject):
    task_added = Signal(str, str, str)
    task_updated = Signal(str, int, int, str)
    task_status_changed = Signal(str, str)
    task_finished = Signal(str, str, str, str)
    task_removed = Signal(str)
    verification_needed = Signal(str, str)
    cover_updated = Signal(str, str)
    library_changed = Signal()
    shutdown_finished = Signal()
    batch_error = Signal(str)

    def __init__(self, downloader, store=None):
        super().__init__()
        self.store = store or downloader.store or LibraryStore()
        downloader.store = self.store
        self.downloader = downloader
        self.store.recover_tasks()
        self.tasks = [DownloadTask(r) for r in self.store.list_tasks() if r['status'] != 'cancelled']
        self.max_concurrent_tasks = 1
        self.verification_active = False
        self._verification_tasks = set()
        self._closing = False
        self._parsers = []
        self.queue_timer = QTimer(self)
        self.queue_timer.timeout.connect(self.process_queue)
        self.queue_timer.start(500)

    def restore_ui(self):
        for t in self.tasks:
            if t.status == 'finished':
                self.task_finished.emit(t.id, t.title, t.filepath, t.cover_url)
            else:
                self.task_added.emit(t.id, t.title, t.cover_url)
                self.task_updated.emit(t.id, *t.progress, t.status_msg)
                self.task_status_changed.emit(t.id, t.status)

    def set_max_concurrent_tasks(self, count):
        self.max_concurrent_tasks = max(1, int(count))
        self.process_queue()

    def add_single_task(self, book_url, save_dir, fmt, book_info=None, chapter_indices=None,
                        split_files=False, delay=-1, chapter_limit=0, title=None):
        book_url = source_identity(book_url)
        options = dict(book_url=book_url, save_dir=os.path.abspath(save_dir), fmt=fmt,
                       book_info=book_info, chapter_indices=chapter_indices, split_files=split_files,
                       delay=delay, chapter_limit=chapter_limit)
        tid = self.store.create_task('single', options, title or (book_info or {}).get('title') or book_url,
                                     cover_url=(book_info or {}).get('cover_url'))
        self._add_saved_task(tid)
        return tid

    def add_export_task(self, book_id, chapter_ids, fmt, save_dir, split_files=False):
        book = self.store.get_book(book_id)
        options = dict(save_dir=os.path.abspath(save_dir), fmt=fmt, split_files=split_files)
        tid = self.store.create_task('export', options, book['title'], book_id, book['cover_url'])
        try:
            self.store.set_task_chapters(tid, book_id, chapter_ids)
        except Exception:
            self.store.delete_task(tid)
            raise
        self._add_saved_task(tid)
        return tid

    def _add_saved_task(self, tid):
        task = DownloadTask(self.store.get_task(tid))
        self.tasks.append(task)
        self.task_added.emit(task.id, task.title, task.cover_url)

    def add_batch_task(self, rank_url, save_dir, top_n=5, chapters_count=0, fmt='txt', split_files=False, delay=-1):
        """Resolve a rank page, then persist one ordinary task per selected book."""
        parser = RankParserWorker(self.downloader, rank_url)
        self._parsers.append(parser)
        def parsed(books):
            if not self._closing:
                for book in books[:top_n]:
                    self.add_single_task(book['url'], save_dir, fmt, chapter_limit=chapters_count,
                                         split_files=split_files, delay=delay, title=book.get('title'))
        parser.finished_signal.connect(parsed)
        parser.error_signal.connect(self.batch_error)
        parser.start()
        return parser

    def get_task(self, tid):
        return next((t for t in self.tasks if t.id == tid), None)

    def _refresh(self, tid):
        task, row = self.get_task(tid), self.store.get_task(tid)
        if task and row:
            task.refresh(row)
        return task

    def _status(self, task, status):
        self.store.update_task(task.id, status=status)
        task.refresh(self.store.get_task(task.id))
        self.task_status_changed.emit(task.id, task.status)

    def process_queue(self):
        if self._closing:
            if self.is_idle():
                self.queue_timer.stop()
                self.shutdown_finished.emit()
            return
        if self.verification_active:
            return
        active = sum(t.worker is not None and t.worker.isRunning() and not t.worker.is_paused for t in self.tasks)
        for task in self.tasks:
            if active >= self.max_concurrent_tasks:
                break
            if task.status == 'waiting':
                busy = any(other.id != task.id and other.worker and other.worker.isRunning() and
                    ((task.book_id and other.book_id == task.book_id) or
                     (task.kwargs.get('book_url') and other.kwargs.get('book_url') == task.kwargs['book_url']))
                    for other in self.tasks)
                if not busy and self._start(task):
                    active += 1

    def _start(self, task):
        if task.worker and task.worker.isRunning():
            if task.worker.is_stopped:
                return False
            self._status(task, 'running')
            task.worker.resume()
            return True
        if task.worker:
            task.worker.deleteLater()
        o = task.kwargs
        worker = DownloadWorker(self.downloader, o.get('book_url'), o['save_dir'], o['fmt'],
                                book_info=o.get('book_info'), store=self.store, task_id=task.id)
        task.worker = worker
        worker.task_progress.connect(self._on_worker_progress)
        worker.task_result.connect(self._on_worker_finished)
        worker.task_error.connect(self._on_worker_error)
        worker.task_verification.connect(self._on_verification_needed)
        worker.task_stopped.connect(self._on_worker_stopped)
        self._status(task, 'running')
        worker.start()
        return True

    def start_task(self, tid):
        task = self.get_task(tid)
        if task and task.status in ('paused', 'error', 'waiting'):
            self._status(task, 'waiting')
            self.process_queue()

    def pause_task(self, tid):
        task = self._refresh(tid)
        if task and task.status in ('running', 'waiting'):
            if task.worker and task.worker.isRunning():
                task.worker.pause()
            self._status(task, 'paused')

    def cancel_task(self, tid):
        task = self._refresh(tid)
        if task and task.status != 'finished':
            self._status(task, 'cancelled')
            if task.worker and task.worker.isRunning():
                task.worker.stop()
            self.task_removed.emit(tid)
            self._verification_tasks.discard(tid)
            self.verification_active = bool(self._verification_tasks)

    def start_all(self):
        for t in self.tasks:
            if t.status in ('paused', 'error'):
                self._status(t, 'waiting')
        self.process_queue()

    def pause_all(self):
        for t in self.tasks:
            self.pause_task(t.id)

    def cancel_all(self):
        for t in self.tasks:
            self.cancel_task(t.id)

    def stop_all(self):
        """Asynchronous shutdown, without terminating database-writing threads."""
        self._closing = True
        for t in self.tasks:
            self._refresh(t.id)
            if t.status in ('running', 'waiting', 'verifying'):
                self._status(t, 'paused')
            if t.worker and t.worker.isRunning():
                t.worker.stop()

    def is_idle(self):
        return not any(t.worker and t.worker.isRunning() for t in self.tasks) and not any(
            p.isRunning() for p in self._parsers)

    def delete_finished_record(self, tid):
        task = self.get_task(tid)
        if task and task.status == 'finished' and not (task.worker and task.worker.isRunning()):
            self.store.delete_task(tid)
            self.tasks.remove(task)
            if task.worker:
                task.worker.deleteLater()
            return True
        return False

    def clear_finished_records(self):
        return [t.id for t in list(self.tasks) if self.delete_finished_record(t.id)]

    def delete_book(self, book_id):
        for task in self.tasks:
            self._refresh(task.id)
        related = [t for t in self.tasks if t.book_id == book_id]
        if any(t.worker and t.worker.isRunning() for t in related):
            raise ValueError('本书任务仍在运行，请取消任务并等待停止后再删除')
        self.store.delete_book(book_id)
        for t in related:
            self.tasks.remove(t)
            self.task_removed.emit(t.id)
            if t.worker:
                t.worker.deleteLater()
        self.library_changed.emit()

    @Slot(str, int, int, str)
    def _on_worker_progress(self, tid, current, total, msg):
        task = self._refresh(tid)
        if task and task.status != 'cancelled':
            task.progress = (current, total)
            self.task_updated.emit(tid, current, total, msg)
            self.library_changed.emit()

    @Slot(str, str)
    def _on_worker_finished(self, tid, filepath):
        task = self._refresh(tid)
        if task:
            self.task_status_changed.emit(tid, task.status)
            self.task_finished.emit(tid, task.title, filepath, task.cover_url)
            self.library_changed.emit()

    @Slot(str, str)
    def _on_worker_error(self, tid, error):
        task = self._refresh(tid)
        if task and task.status != 'cancelled':
            self.task_updated.emit(tid, *task.progress, '错误：' + error)
            self.task_status_changed.emit(tid, task.status)
            self.library_changed.emit()

    @Slot(str)
    def _on_worker_stopped(self, tid):
        task = self._refresh(tid)
        if task:
            self.task_status_changed.emit(tid, task.status)

    @Slot(str, str)
    def _on_verification_needed(self, tid, url):
        self._verification_tasks.update(t.id for t in self.tasks if t.status in ('running', 'waiting'))
        self._verification_tasks.add(tid)
        self.verification_active = True
        self.pause_all()
        task = self._refresh(tid)
        if task and task.status != 'cancelled':
            self.verification_needed.emit(tid, url)

    def resolve_verification(self):
        ids, self._verification_tasks = self._verification_tasks, set()
        self.verification_active = False
        for tid in ids:
            task = self.get_task(tid)
            if task and task.status in ('paused', 'verifying'):
                self._status(task, 'waiting')
        self.process_queue()

    def update_task_title(self, tid, new_title):
        task = self.get_task(tid)
        if task:
            self.store.update_task(tid, title=new_title)
            task.title = new_title
            self.task_updated.emit(tid, *task.progress, task.status_msg)
