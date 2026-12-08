import os
import time
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSpinBox, QComboBox, QCheckBox, QPushButton, QGroupBox, QRadioButton, QLineEdit
from downloader import VerificationError

# 批量下载工作线程
class BatchDownloadWorker(QThread):
    progress_signal = Signal(int, int, str) # 当前书籍索引, 总书籍数, 当前状态
    log_signal = Signal(str)
    finished_signal = Signal(str) # 摘要
    error_signal = Signal(str)
    verification_needed_signal = Signal(str)

    def __init__(self, downloader, rank_url, save_dir, top_n=5, chapters_count=0, fmt='txt', split_files=False, delay=-1):
        super().__init__()
        self.downloader = downloader
        self.rank_url = rank_url
        self.save_dir = save_dir
        self.top_n = top_n
        self.chapters_count = chapters_count # 0 表示全部
        self.fmt = fmt
        self.split_files = split_files
        self.delay = delay
        self.is_paused = False
        self.is_stopped = False

    def pause(self):
        self.is_paused = True
        self.log_signal.emit("批量下载已暂停")

    def resume(self):
        self.is_paused = False
        self.log_signal.emit("批量下载继续")

    def stop(self):
        self.is_stopped = True
        self.is_paused = False
        self.log_signal.emit("正在停止批量下载...")

    def check_control_status(self):
        if self.is_stopped:
            raise Exception("用户停止下载")
        
        while self.is_paused:
            time.sleep(0.1)
            if self.is_stopped:
                raise Exception("用户停止下载")

    def run(self):
        try:
            self.log_signal.emit(f"正在分析榜单页面: {self.rank_url}")
            books = self.downloader.get_rank_books(self.rank_url)
            
            if not books:
                self.error_signal.emit("未在当前页面找到书籍链接，请确认这是榜单/书库页面。")
                return

            # 应用前 N 本限制
            target_books = books[:self.top_n]
            total_books = len(target_books)
            
            self.log_signal.emit(f"发现 {len(books)} 本书，将下载前 {total_books} 本")
            
            # 创建目录
            if not os.path.exists(self.save_dir):
                os.makedirs(self.save_dir)

            # 预先获取所有书籍信息以更新标题
            self.log_signal.emit("正在预获取书籍信息以更新标题...")
            for i, book in enumerate(target_books):
                self.check_control_status()
                try:
                    # 快速获取信息，不获取章节内容，仅为了标题
                    # 注意：get_book_info 会获取章节列表，速度可能稍慢，但为了准确标题是必要的
                    self.progress_signal.emit(i, total_books, f"正在获取书籍信息 [{i+1}/{total_books}]")
                    book_info = self.downloader.get_book_info(book['url'])
                    # 更新书籍列表中的标题
                    target_books[i]['title'] = book_info['title']
                    target_books[i]['author'] = book_info['author']
                    target_books[i]['book_info'] = book_info # 缓存起来后续使用
                    
                    # 立即发送更新信号给UI
                    self.progress_signal.emit(i, total_books, f"已获取: {book_info['title']}")
                    
                    # 防止请求过快
                    time.sleep(0.5)
                except Exception as e:
                    self.log_signal.emit(f"获取书籍信息失败: {book.get('url')} - {str(e)}")
                    # 失败不影响继续，只是标题可能不准

            # --- 保存书籍元数据到 CSV ---
            try:
                import csv
                csv_path = os.path.join(self.save_dir, "books_metadata.csv")
                
                # 使用追加模式，避免覆盖已有数据
                file_exists = os.path.exists(csv_path)
                
                with open(csv_path, 'a', newline='', encoding='utf-8-sig') as f:
                    writer = csv.writer(f)
                    if not file_exists:
                        writer.writerow(['书名', 'URL', '状态', '在读人数', '最新章节', '更新时间'])
                    
                    for book in target_books:
                        writer.writerow([
                            book.get('title', ''),
                            book.get('url', ''),
                            book.get('status', '未知'),
                            book.get('reading_count', '未知'),
                            book.get('last_update', '未知'),
                            book.get('update_time', '未知')
                        ])
                
                self.log_signal.emit(f"已保存书籍运营数据到: {csv_path}")
            except Exception as e:
                self.log_signal.emit(f"保存元数据失败: {str(e)}")
                import traceback
                self.log_signal.emit(traceback.format_exc())

            success_count = 0

            for i, book in enumerate(target_books):
                # 在书籍之间检查状态
                self.check_control_status()

                try:
                    # 使用缓存的 info 或者重新获取（如果之前失败了）
                    if 'book_info' in book:
                        book_info = book['book_info']
                    else:
                        self.log_signal.emit(f"[{i+1}/{total_books}] 正在获取书籍信息: {book['url']}")
                        book_info = self.downloader.get_book_info(book['url'])
                    
                    real_title = book_info['title']
                    
                    self.log_signal.emit(f"[{i+1}/{total_books}] 开始下载: {real_title}")
                    self.progress_signal.emit(i, total_books, f"正在下载: {real_title}")
                    
                    # 确定章节
                    indices = None
                    if self.chapters_count > 0:
                        self.log_signal.emit(f"  - 限制更新/下载 {self.chapters_count} 章")
                    
                    # 定义回调
                    def callback(curr, tot, title):
                        # 发送详细进度信息：[第几本/共几本] 书名 (第几章/共几章)
                        status_msg = f"正在下载 [{i+1}/{total_books}]: {real_title} ({curr}/{tot} 章)"
                        self.progress_signal.emit(i, total_books, status_msg)
                    
                    # 保存
                    if self.fmt == 'txt':
                        filepath = self.downloader.save_to_txt(
                            book_info, 
                            self.save_dir, 
                            callback,
                            chapter_indices=indices,
                            split_files=self.split_files,
                            control_callback=self.check_control_status,
                            delay=self.delay,
                            max_chapters=self.chapters_count
                        )
                    elif self.fmt == 'md':
                        filepath = self.downloader.save_to_md(
                            book_info, 
                            self.save_dir, 
                            callback,
                            chapter_indices=indices,
                            split_files=self.split_files,
                            control_callback=self.check_control_status,
                            delay=self.delay,
                            max_chapters=self.chapters_count
                        )
                    else: # epub格式
                        filepath = self.downloader.save_to_epub(
                            book_info, 
                            self.save_dir, 
                            callback,
                            chapter_indices=indices,
                            control_callback=self.check_control_status,
                            delay=self.delay,
                            max_chapters=self.chapters_count
                        )
                    
                    self.log_signal.emit(f"[{i+1}/{total_books}] 完成: {real_title} -> {filepath}")
                    success_count += 1
                    
                except Exception as e:
                    if str(e) == "用户停止下载":
                        raise e
                    
                    if isinstance(e, VerificationError) or "验证码" in str(e):
                        self.error_signal.emit(f"检测到验证码，批量下载已停止。请手动验证后重试。")
                        return

                    self.log_signal.emit(f"[{i+1}/{total_books}] 失败: {book.get('title', 'Unknown')} - {str(e)}")
                    # 继续下一本书
                
                # 小延迟
                time.sleep(1)

            self.finished_signal.emit(f"批量下载完成! 成功: {success_count}/{total_books}\n保存位置: {self.save_dir}")

        except Exception as e:
            if str(e) == "用户停止下载":
                self.error_signal.emit("批量下载已停止")
            else:
                self.error_signal.emit(f"批量下载出错: {str(e)}")

# 获取榜单/分类书籍列表的工作线程
class RankParserWorker(QThread):
    finished_signal = Signal(list)
    error_signal = Signal(str)

    def __init__(self, downloader, rank_url, html_content=None):
        super().__init__()
        self.downloader = downloader
        self.rank_url = rank_url
        self.html_content = html_content

    def run(self):
        try:
            if self.html_content:
                books = self.downloader.parse_rank_books(self.html_content)
            else:
                books = self.downloader.get_rank_books(self.rank_url)
            self.finished_signal.emit(books)
        except Exception as e:
            self.error_signal.emit(str(e))

# 获取书籍信息的工作线程
class BookInfoWorker(QThread):
    finished_signal = Signal(dict)
    error_signal = Signal(str)
    
    def __init__(self, downloader, url):
        super().__init__()
        self.downloader = downloader
        self.url = url
        
    def run(self):
        try:
            info = self.downloader.get_book_info(self.url)
            self.finished_signal.emit(info)
        except Exception as e:
            self.error_signal.emit(str(e))

# 下载工作线程
class DownloadWorker(QThread):
    progress_signal = Signal(int, int, str)
    finished_signal = Signal(str)
    error_signal = Signal(str)
    verification_needed_signal = Signal(str)
    task_progress = Signal(str, int, int, str)
    task_result = Signal(str, str)
    task_error = Signal(str, str)
    task_verification = Signal(str, str)
    task_stopped = Signal(str)

    def __init__(self, downloader, book_url, save_dir, fmt, book_info=None,
                 chapter_indices=None, split_files=False, delay=-1, chapter_limit=0,
                 store=None, task_id=None):
        super().__init__()
        import threading
        from library_store import LibraryStore
        self.downloader = downloader
        self.book_info = book_info
        self.store = store or downloader.store or LibraryStore()
        self.task_id = task_id or self.store.create_task('single', dict(
            book_url=book_url, save_dir=os.path.abspath(save_dir), fmt=fmt,
            book_info=book_info, chapter_indices=chapter_indices,
            split_files=split_files, delay=delay, chapter_limit=chapter_limit),
            (book_info or {}).get('title', book_url or '导出书籍'))
        self.is_paused = False
        self.is_stopped = False
        self._awake = threading.Event()
        self._awake.set()

    def pause(self):
        self.is_paused = True
        self._awake.clear()

    def resume(self):
        self.is_paused = False
        self._awake.set()

    def stop(self):
        self.is_stopped = True
        self._awake.set()

    def check_control_status(self):
        from library_service import DownloadCancelled
        while True:
            if self.is_stopped:
                raise DownloadCancelled('任务已停止，已入库章节保留')
            if self._awake.wait(0.1):
                return

    def run(self):
        from library_service import LibraryService, DownloadCancelled
        def progress(current, total, message):
            self.progress_signal.emit(current, total, message)
            self.task_progress.emit(self.task_id, current, total, message)

        def verify(url):
            self.pause()
            self.store.update_task(self.task_id, status='verifying', message='等待浏览器验证')
            self.verification_needed_signal.emit(url)
            self.task_verification.emit(self.task_id, url)
            self.check_control_status()

        try:
            path = LibraryService(self.store, self.downloader).run(
                self.task_id, self.check_control_status, progress, verify)
            self.finished_signal.emit(path)
            self.task_result.emit(self.task_id, path)
        except DownloadCancelled:
            row = self.store.get_task(self.task_id)
            if row and row['status'] != 'cancelled':
                self.store.update_task(self.task_id, status='paused', message='任务已暂停')
            self.task_stopped.emit(self.task_id)
        except Exception as exc:
            message = str(exc)
            try:
                row = self.store.get_task(self.task_id)
                if row and row['status'] not in ('cancelled', 'finished'):
                    self.store.update_task(self.task_id, status='error', message=message)
            except Exception as storage_error:
                message += '\n无法保存失败状态：' + str(storage_error)
            self.error_signal.emit(message)
            self.task_error.emit(self.task_id, message)


class TitleCorrectionWorker(QThread):
    title_updated = Signal(str, str) # task_id, new_title

    def __init__(self, downloader, tasks):
        """
        tasks: list of (task_id, book_url)
        """
        super().__init__()
        self.downloader = downloader
        self.tasks = tasks

    def run(self):
        for task_id, book_url in self.tasks:
            if self.isInterruptionRequested():
                break
            try:
                # 仅获取 info，不下载
                book_info = self.downloader.get_book_info(book_url)
                if book_info and book_info.get('title'):
                    self.title_updated.emit(task_id, book_info['title'])
                time.sleep(0.5) # 避免请求过快
            except:
                pass # 失败忽略，保持原样
