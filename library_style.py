"""Shared presentation for the native library; no application-wide style changes."""
from html import escape

from PySide6.QtCore import Qt, QSize, QRectF, QRect, QEvent
from PySide6.QtGui import QColor, QFont, QPixmap, QTextCursor, QTextBlockFormat, QPainter, QPalette
from PySide6.QtWidgets import QLabel, QStyledItemDelegate, QStyle, QComboBox, QStyleFactory, QStyleOption, QStyleOptionButton


STYLE = """
QWidget { font-family: 'Microsoft YaHei UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;
          font-size: 13px; color: #292e31; }
QWidget#libraryRoot, QDialog { background: #f6f5f2; }
QLabel { background: transparent; }
QLabel#pageTitle { font-size: 26px; font-weight: 700; }
QLabel#bookTitle { font-size: 23px; font-weight: 700; }
QLabel#sectionTitle { font-size: 14px; font-weight: 600; }
QLabel#muted { color: #686e65; font-size: 12px; }
QLabel#eyebrow { color: #77695e; font-size: 11px; font-weight: 600; }
QLabel#badge { background: #edf3ed; color: #477052; border-radius: 5px; padding: 5px 9px; font-size: 11px; }
QFrame#sidebar { background: #f0efeb; border: 1px solid #e6e4de; border-radius: 12px; }
QFrame#card { background: #ffffff; border: 1px solid #e6e4de; border-radius: 12px; }
QFrame#reader { background: #fffefa; border: 1px solid #e6e4de; border-radius: 12px; }
QFrame#rule { background: #ebe9e3; border: none; min-height: 1px; max-height: 1px; }
QPushButton { background: #ffffff; border: 1px solid #dbddd7; border-radius: 7px;
              padding: 8px 15px; font-weight: 500; min-height: 18px; }
QPushButton:hover { background: #f3f2ee; border-color: #bebfb8; }
QPushButton:pressed { background: #eae9e4; }
QPushButton:focus { border: 1px solid #bd5946; }
QPushButton#primary { background: #b94732; color: white; border-color: #b94732; }
QPushButton#primary:hover { background: #a63d2b; border-color: #a63d2b; }
QPushButton#primary:pressed { background: #903323; }
QPushButton#primary:focus { border: 2px solid #713026; padding: 7px 14px; }
QPushButton#quiet { background: transparent; border-color: transparent; color: #6d716a; padding: 6px 8px; }
QPushButton#quiet:hover { background: #e8e7e1; color: #292e31; }
QPushButton:disabled, QPushButton#primary:disabled { background: #eeeee9; color: #91948c; border-color: #e4e4de; }
QPushButton::menu-indicator { subcontrol-position: right center; right: 8px; }
QLineEdit { background: #ffffff; border: 1px solid #dfdfd8; border-radius: 7px; padding: 9px 12px; selection-background-color: #f0d6ce; selection-color: #292e31; }
QLineEdit:focus { border-color: #bd5946; }
QComboBox { background: #ffffff; border: 1px solid #dfdfd8; border-radius: 6px; padding: 7px 12px; min-height: 20px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView { background: white; selection-background-color: #f4e7df; selection-color: #292e31; padding: 4px; }
QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { padding: 12px; border-radius: 7px; margin-bottom: 4px; }
QListWidget::item:selected { background: #f4e6dd; color: #512d22; }
QListWidget::item:hover:!selected { background: #eeede7; }
QTextEdit { background: transparent; border: none; selection-background-color: #f0d6ce; selection-color: #292e31; }
QTextEdit#readingText { font-size: 16px; color: #3e423c; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 2px; }
QScrollBar::handle:vertical { background: #d1d1c8; min-height: 28px; border-radius: 2px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QSplitter::handle { background: transparent; width: 12px; }
QCheckBox { spacing: 9px; padding: 6px 0; }
QCheckBox::indicator { width: 16px; height: 16px; }
QMenu { background: #fffefa; border: 1px solid #deddd5; padding: 7px; }
QMenu::item { padding: 9px 22px; border-radius: 5px; }
QMenu::item:selected { background: #f4e6dd; color: #512d22; }
QMenu::separator { height: 1px; background: #e6e4de; margin: 6px; }
QProgressBar { border: none; background: #e8e9e1; border-radius: 3px; min-height: 5px; max-height: 5px; }
QProgressBar::chunk { background: #78927c; border-radius: 3px; }
QToolTip { color: #292e31; background: #fffefa; border: 1px solid #deddd5; padding: 6px; }
"""


def label(text='', name='muted'):
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setTextFormat(Qt.PlainText)
    return widget


class LibraryComboBox(QComboBox):
    """Keep the native drop-down affordance visible with the library stylesheet."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._arrow_style = QStyleFactory.create('Fusion')
        self._arrow_style.setParent(self)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        option = QStyleOption()
        option.initFrom(self)
        option.rect = QRect(self.width() - 24, (self.height() - 12) // 2, 12, 12)
        self._arrow_style.drawPrimitive(QStyle.PE_IndicatorArrowDown, option, painter, self)


class ImportBookDelegate(QStyledItemDelegate):
    """A full-row checkbox target with the platform's standard checkbox drawing."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._checkbox_style = QStyleFactory.create('Fusion')
        self._checkbox_style.setParent(self)

    def sizeHint(self, option, index):
        return QSize(220, 76)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 3, 0, -3)
        if option.state & (QStyle.State_Selected | QStyle.State_MouseOver):
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#f4e6dd' if option.state & QStyle.State_Selected else '#e9e8e2'))
            painter.drawRoundedRect(rect, 7, 7)
        check = QStyleOptionButton()
        check.initFrom(option.widget)
        check.palette = QPalette()
        check.rect = QRect(rect.left() + 12, rect.center().y() - 8, 16, 16)
        check.palette.setColor(QPalette.Base, QColor('#ffffff'))
        check.palette.setColor(QPalette.Button, QColor('#ffffff'))
        check.palette.setColor(QPalette.Text, QColor('#292e31'))
        checked = index.data(Qt.CheckStateRole) in (Qt.Checked, Qt.Checked.value)
        check.state = QStyle.State_Enabled | (QStyle.State_On if checked else QStyle.State_Off)
        self._checkbox_style.drawPrimitive(QStyle.PE_IndicatorCheckBox, check, painter, option.widget)
        font = QFont(option.font)
        for i, line in enumerate(str(index.data()).split('\n')[:2]):
            font.setPixelSize(13 if i == 0 else 11)
            font.setBold(i == 0)
            painter.setFont(font)
            painter.setPen(QColor('#292e31' if i == 0 else '#686e65'))
            text = painter.fontMetrics().elidedText(line, Qt.ElideRight, rect.width() - 54)
            painter.drawText(rect.adjusted(40, 12 + 25 * i, -12, -30 if i == 0 else -5), Qt.AlignVCenter, text)
        if option.state & QStyle.State_HasFocus:
            painter.setPen(QColor('#bd5946'))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 7, 7)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        clicked = event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton and option.rect.contains(event.position().toPoint())
        keyed = event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Space, Qt.Key_Select)
        if clicked or keyed:
            checked = index.data(Qt.CheckStateRole) in (Qt.Checked, Qt.Checked.value)
            state = Qt.Unchecked if checked else Qt.Checked
            return model.setData(index, state.value, Qt.CheckStateRole)
        return False


def set_reading_text(edit, text):
    """Keep text copyable and literal, with comfortable paragraph spacing."""
    edit.setPlainText(text)
    cursor = QTextCursor(edit.document())
    cursor.select(QTextCursor.Document)
    block = QTextBlockFormat()
    block.setLineHeight(170, QTextBlockFormat.ProportionalHeight.value)
    block.setBottomMargin(4)
    cursor.mergeBlockFormat(block)
    current = edit.document().begin()
    while current.isValid():
        if not current.text().strip():
            spacer = QTextBlockFormat()
            spacer.setLineHeight(50, QTextBlockFormat.ProportionalHeight.value)
            spacer.setBottomMargin(0)
            QTextCursor(current).mergeBlockFormat(spacer)
        current = current.next()
    edit.moveCursor(QTextCursor.Start)


def cached_cover(store, book):
    asset = store.get_asset(book['id'], book['cover_url']) if book.get('cover_url') else None
    path = store.asset_path(asset['path']) if asset and asset.get('path') else None
    return str(path) if path and path.is_file() else ''


class BookDelegate(QStyledItemDelegate):
    """Paint a small cover and readable metadata without one QWidget per book."""
    colors = [('#dfe6dd', '#43584a'), ('#eadfd4', '#795841'), ('#e0e3ec', '#535d7a')]

    def sizeHint(self, option, index):
        return QSize(245, 98)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 3, 0, -3)
        selected = bool(option.state & QStyle.State_Selected)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#ffffff' if selected else '#f0efeb'))
        if option.state & QStyle.State_MouseOver and not selected:
            painter.setBrush(QColor('#e9e8e2'))
        painter.drawRoundedRect(rect, 8, 8)
        if selected:
            painter.setBrush(QColor('#b94732'))
            painter.drawRoundedRect(QRectF(rect.left(), rect.top() + 26, 3, 36), 1.5, 1.5)
        data = index.data(Qt.UserRole + 2) or {}
        cover = QRectF(rect.left() + 13, rect.top() + 13, 45, 65)
        bg, fg = self.colors[sum(map(ord, data.get('title', ''))) % len(self.colors)]
        painter.setBrush(QColor(bg))
        painter.drawRoundedRect(cover, 4, 4)
        pixmap = QPixmap(data.get('cover_path', ''))
        if not pixmap.isNull():
            scaled = pixmap.scaled(45, 65, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            painter.drawPixmap(int(cover.center().x() - scaled.width()/2), int(cover.center().y() - scaled.height()/2), scaled)
        else:
            font = QFont(option.font)
            font.setPixelSize(17)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QColor(fg))
            painter.drawText(cover, Qt.AlignCenter, '\n'.join(data.get('title', '书')[:2]))
        x = rect.left() + 70
        width = rect.width() - 84
        for y, value, size, color, bold in [
            (15, data.get('title', ''), 14, '#292e31', True),
            (40, data.get('author') or '作者未知', 12, '#686e65', False),
            (63, '%s · %d/%d 章' % ('本地' if data.get('source') == 'local' else '番茄', data.get('ready', 0), data.get('total', 0)), 11, '#686e65', False),
        ]:
            font = QFont(option.font)
            font.setPixelSize(size)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(QColor(color))
            value = painter.fontMetrics().elidedText(value, Qt.ElideRight, width)
            painter.drawText(QRectF(x, rect.top() + y, width, 21), Qt.AlignLeft | Qt.AlignVCenter, value)
        if option.state & QStyle.State_HasFocus:
            painter.setPen(QColor('#bd5946'))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 8, 8)
        painter.restore()


class ChapterDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(210, 62)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 2, 0, -2)
        selected = bool(option.state & QStyle.State_Selected)
        painter.setPen(Qt.NoPen)
        if selected or option.state & QStyle.State_MouseOver:
            painter.setBrush(QColor('#f4e6dd' if selected else '#f3f3ed'))
            painter.drawRoundedRect(rect, 6, 6)
        data = index.data(Qt.UserRole + 2) or {}
        font = QFont(option.font)
        font.setPixelSize(13)
        font.setBold(selected)
        painter.setFont(font)
        painter.setPen(QColor('#512d22' if selected else '#353b36'))
        title = painter.fontMetrics().elidedText(data.get('title', ''), Qt.ElideRight, rect.width() - 25)
        painter.drawText(rect.adjusted(12, 7, -12, -28), Qt.AlignVCenter, title)
        status = data.get('status', 'pending')
        text, color = {'ready': ('已下载', '#58745f'), 'pending': ('未下载', '#686e65'),
                       'error': ('下载失败 · 可重试', '#a04a37'), 'verifying': ('等待验证', '#966629')}.get(status, (status, '#686e65'))
        font.setPixelSize(11)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(rect.adjusted(12, 30, -12, -7), Qt.AlignVCenter, text)
        if option.state & QStyle.State_HasFocus:
            painter.setPen(QColor('#bd5946'))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 6, 6)
        painter.restore()


def import_details(draft):
    def safe(value):
        return escape(str(value)).replace('\n', '<br>')
    headings = ''.join('<p style="margin:6px 0">%s. %s</p>' % (c['ordinal'] + 1, safe(c['title'])) for c in draft.chapters)
    text = '\n\n'.join(b['data'] for b in draft.chapters[0]['blocks'] if b['type'] == 'text')[:6000] if draft.chapters else ''
    warnings = '<br>'.join(safe(w) for w in draft.warnings)
    return '''<style>p {line-height:160%%} h3 {font-size:13px;color:#77695e;margin-top:24px}</style>
        <h2 style="font-size:23px">%s</h2><p style="color:#686e65">%s · %d 章</p>
        %s<h3>内容简介</h3><p>%s</p><h3>章节顺序</h3>%s<h3>首章预览</h3><p>%s</p>
        <h3>原始文件</h3><p style="color:#686e65;font-size:12px">%s</p>''' % (
        safe(draft.title), safe(draft.author or '作者未知'), len(draft.chapters),
        '<p style="color:#a04a37">' + warnings + '</p>' if warnings else '',
        safe(draft.introduction or '未提供简介'), headings, safe(text), safe(draft.path))
