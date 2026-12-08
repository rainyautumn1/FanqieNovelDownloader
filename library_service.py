"""Download into the library, then export. No Qt dependency."""
import time

from library_exports import LibraryExporter


class DownloadCancelled(Exception):
    pass


class LibraryService:
    def __init__(self, store, downloader):
        self.store, self.downloader = store, downloader

    def _assets(self, book_id, urls, control):
        for url in dict.fromkeys(u for u in urls if u):
            control()
            if self.store.asset_bytes(book_id, url):
                continue
            try:
                data = self.downloader.get_image_content(url)
                self.store.save_asset(book_id, url, data, '' if data else '图片获取失败')
            except DownloadCancelled:
                raise
            except Exception as exc:
                self.store.save_asset(book_id, url, error=str(exc))

    def run(self, task_id, control=lambda: None, progress=lambda *args: None, verification=None):
        from downloader import VerificationError

        task = self.store.get_task(task_id)
        options = task['options']
        control()
        if not task['target_ready']:
            info = options.get('book_info') or self.downloader.get_book_info(options['book_url'])
            if not info.get('chapters'):
                raise ValueError('未找到章节，请确认书籍目录或登录权限')
            book_id = self.store.sync_catalog(info, options['book_url'])
            catalog = self.store.chapters(book_id, include_content=False)
            indices = options.get('chapter_indices')
            if indices is None:
                limit = options.get('chapter_limit', 0)
                selected = catalog[:limit] if limit > 0 else catalog
            else:
                if not indices or any(i < 0 or i >= len(catalog) for i in indices):
                    raise ValueError('所选章节范围无效')
                selected = [catalog[i] for i in sorted(set(indices))]
            if not selected:
                raise ValueError('没有需要处理的章节')
            self.store.set_task_chapters(task_id, book_id, [c['id'] for c in selected])
            self.store.update_task(task_id, title=info['title'], cover_url=info.get('cover_url') or '')
        task = self.store.get_task(task_id)
        book_id = task['book_id']
        chapters = self.store.task_chapters(task_id, include_content=False)
        if not chapters:
            raise ValueError('任务没有章节')
        book = self.store.get_book(book_id)
        if task['kind'] != 'export':
            self.store.update_task(task_id, stage='download')
            for index, header in enumerate(chapters):
                chapter = self.store.get_chapter(header['id'])
                control()
                if chapter['status'] != 'ready':
                    while True:
                        try:
                            blocks = self.downloader.get_chapter_content(chapter['source_url'])
                            control()
                            self.store.save_content(chapter['id'], blocks)
                            chapter['blocks'] = blocks
                            break
                        except VerificationError as exc:
                            self.store.chapter_error(chapter['id'], exc, 'verifying')
                            if not verification:
                                raise
                            verification(chapter['source_url'])
                            control()
                        except DownloadCancelled:
                            raise
                        except Exception as exc:
                            self.store.chapter_error(chapter['id'], exc)
                            raise
                    # Only actual chapter requests incur a rate-limit delay.
                    delay = options.get('delay', -1)
                    deadline = time.monotonic() + (0.75 if delay < 0 else delay)
                    while time.monotonic() < deadline:
                        control()
                        time.sleep(min(0.1, max(0, deadline - time.monotonic())))
                if task['stage'] != 'export':
                    self._assets(book_id, [b['data'] for b in chapter['blocks'] if b['type'] == 'image'], control)
                msg = '已入库：' + chapter['title']
                self.store.update_task(task_id, current=index + 1, total=len(chapters), message=msg)
                progress(index + 1, len(chapters), msg)
            if task['stage'] != 'export':
                self._assets(book_id, [book['cover_url']], control)
        control()
        self.store.update_task(task_id, stage='export', current=0, total=len(chapters))
        def export_progress(current, total, message):
            self.store.update_task(task_id, current=current, total=total, message=message)
            progress(current, total, message)
        path, warning = LibraryExporter(self.store).export_book(
            book_id, [c['id'] for c in chapters], options['fmt'], options['save_dir'],
            options.get('split_files', False), control, export_progress)
        # Successful publication is a terminal commit, even if cancellation arrives
        # just after the final file replacement.
        self.store.update_task(task_id, status='finished', stage='done', filepath=path,
                               current=len(chapters), total=len(chapters), message=warning or '已完成')
        return path
