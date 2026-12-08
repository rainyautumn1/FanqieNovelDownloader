"""Preview and import this application's native exports without changing inputs."""
import json
import os
import posixpath
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup
from ebooklib import epub, ITEM_IMAGE

from library_store import digest, encoded, plain_text


@dataclass
class ImportDraft:
    path: str
    title: str
    author: str = ''
    introduction: str = ''
    cover_url: str = ''
    chapters: list = field(default_factory=list)
    assets: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    fingerprint: str = ''
    needs_single_chapter: bool = False


def _read(path, encoding):
    try:
        return path.read_text(encoding=encoding)
    except UnicodeError as exc:
        raise ValueError('%s：编码不匹配，请选择正确的编码后重新预览' % path.name) from exc


def _blocks(text):
    # These two image syntaxes are emitted by our TXT and Markdown formatters.
    pattern = re.compile(r'!\[[^\]]*\]\(([^\n]+?)\)|\[图片(?:下载失败)?:\s*([^\]\n]+)\]')
    blocks, cursor = [], 0
    def add_text(value):
        for paragraph in re.split(r'\n\s*\n', value.strip()):
            if paragraph.strip():
                blocks.append({'type': 'text', 'data': paragraph.strip()})
    for match in pattern.finditer(text):
        add_text(text[cursor:match.start()])
        blocks.append({'type': 'image', 'data': (match.group(1) or match.group(2)).strip()})
        cursor = match.end()
    add_text(text[cursor:])
    return blocks


def _metadata(text, draft, markdown):
    title = re.search(r'^# (.+)$' if markdown else r'^Title:\s*(.+)$', text, re.M)
    author = re.search(r'^\*\*Author:\*\*\s*(.+)$' if markdown else r'^Author:\s*(.+)$', text, re.M)
    if title:
        draft.title = title.group(1).strip()
    if author:
        draft.author = author.group(1).strip()
    cover = re.search(r'!\[封面\]\(([^\n]+)\)|\[封面:\s*([^\]\n]+)\]', text)
    if cover:
        draft.cover_url = (cover.group(1) or cover.group(2)).strip()
    if markdown:
        intro = re.search(r'^## 简介\s*\n([\s\S]*?)(?:^---\s*$|\Z)', text, re.M)
        if intro:
            draft.introduction = intro.group(1).strip()
    else:
        # Merged TXT has a label; split 000_简介.txt puts the body after ===.
        intro = re.search(r'^简介[:：]\s*\n?([\s\S]*?)(?:^={3,}\s*$|\Z)', text, re.M)
        if intro:
            draft.introduction = intro.group(1).strip()
        elif re.search(r'^Author:', text, re.M):
            parts = re.split(r'^={3,}\s*$', text, maxsplit=1, flags=re.M)
            if len(parts) == 2:
                draft.introduction = parts[1].strip()


def _local_images(draft, root):
    references = [draft.cover_url] + [b['data'] for c in draft.chapters for b in c['blocks'] if b['type'] == 'image']
    for reference in dict.fromkeys(references):
        if not reference or urlsplit(reference).scheme or reference in draft.assets:
            continue
        path = (root / unquote(reference)).resolve()
        if root.resolve() not in path.parents or not path.is_file():
            draft.warnings.append('图片未找到或位于所选目录之外：' + reference)
            continue
        draft.assets[reference] = path.read_bytes()


def _parse_text(path, encoding):
    text = _read(path, encoding).replace('\r\n', '\n')
    md = path.suffix.lower() == '.md'
    draft = ImportDraft(str(path), path.stem)
    pattern = r'^## (?!简介\s*$)(.+?)\s*$' if md else r'^===[ \t]+(.+?)[ \t]+===[ \t]*$'
    matches = list(re.finditer(pattern, text, re.M))
    if matches:
        _metadata(text[:matches[0].start()], draft, md)
        for i, match in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            blocks = _blocks(text[match.end():end])
            if not blocks:
                raise ValueError('空章节：' + match.group(1))
            draft.chapters.append(dict(title=match.group(1).strip(), ordinal=i, blocks=blocks))
    else:
        draft.needs_single_chapter = True
        draft.warnings.append('未识别到可靠的分章标记；需要明确选择作为单章导入')
        draft.chapters = [dict(title=path.stem, ordinal=0, blocks=_blocks(text))]
    _local_images(draft, path.parent)
    draft.fingerprint = digest(path.read_bytes() + encoded({k: digest(v) for k, v in draft.assets.items()}).encode('utf-8'))
    return draft


def _parse_folder(path, encoding):
    files = sorted((p for p in path.iterdir() if p.is_file() and
                    re.match(r'^\d+_', p.name) and p.suffix.lower() in ('.txt', '.md')),
                   key=lambda p: (int(p.name.split('_', 1)[0]), p.name))
    if not files:
        raise ValueError('该目录不是本软件的分章目录')
    numbers = [int(p.name.split('_', 1)[0]) for p in files]
    if len(set(numbers)) != len(numbers):
        raise ValueError('分章目录包含重复序号或混合格式，请分别选择对应格式的目录')
    draft = ImportDraft(str(path), path.name)
    for file, number in zip(files, numbers):
        text = _read(file, encoding)
        md = file.suffix.lower() == '.md'
        if number == 0:
            _metadata(text, draft, md)
            continue
        title = file.stem.split('_', 1)[1]
        if md:
            match = re.match(r'^# (.+)\n', text)
            if match:
                title, text = match.group(1).strip(), text[match.end():]
        blocks = _blocks(text)
        if not blocks:
            raise ValueError('空章节：' + file.name)
        draft.chapters.append(dict(title=title, ordinal=number - 1, blocks=blocks))
    present = [c['ordinal'] for c in draft.chapters]
    if present and present != list(range(max(present) + 1)):
        draft.warnings.append('该目录只包含部分章节，保留原章节序号')
    _local_images(draft, path)
    draft.fingerprint = digest(encoded([(p.name, digest(p.read_bytes())) for p in files]) +
                               encoded({k: digest(v) for k, v in draft.assets.items()}))
    return draft


def _html_blocks(node, resolve_image):
    blocks = []
    buffer = []
    def flush():
        text = ''.join(buffer).strip()
        buffer.clear()
        if text:
            blocks.append({'type': 'text', 'data': text})
    def visit(element):
        name = getattr(element, 'name', None)
        if not name:
            buffer.append(str(element))
        elif name in ('script', 'style', 'h1', 'h2'):
            return
        elif name == 'img':
            flush()
            if element.get('src'):
                blocks.append({'type': 'image', 'data': resolve_image(element['src'])})
        elif name == 'br':
            buffer.append('\n')
        else:
            if name in ('p', 'div', 'section'):
                flush()
            for child in element.children:
                visit(child)
            if name in ('p', 'div', 'section'):
                flush()
    visit(node)
    flush()
    return blocks


def _parse_epub(path):
    draft = ImportDraft(str(path), path.stem, fingerprint=digest(path.read_bytes()))
    try:
        book = epub.read_epub(str(path), options={'ignore_ncx': True})
        for name, field_name in [('title', 'title'), ('creator', 'author'), ('description', 'introduction')]:
            values = book.get_metadata('DC', name)
            if values:
                setattr(draft, field_name, values[0][0])
        prefix = 'import://' + draft.fingerprint + '/'
        for item in book.get_items_of_type(ITEM_IMAGE):
            key = prefix + item.file_name
            draft.assets[key] = item.get_content()
            if 'cover' in item.file_name.lower() or 'cover' in item.id.lower():
                draft.cover_url = key
        for item_id, linear in book.spine:
            item = book.get_item_with_id(item_id)
            if not item or linear == 'no':
                continue
            filename = posixpath.basename(item.file_name).lower()
            if filename in ('intro.xhtml', 'toc.xhtml', 'nav.xhtml', 'cover.xhtml'):
                continue
            soup = BeautifulSoup(item.get_content(), 'xml')
            if soup.select_one('.intro-page, .toc-page'):
                continue
            title_node = soup.find(['h1', 'h2'])
            title = title_node.get_text(strip=True) if title_node else (getattr(item, 'title', None) or '第%d章' % (len(draft.chapters) + 1))
            def resolve_image(src):
                if urlsplit(src).scheme:
                    return src
                name = posixpath.normpath(posixpath.join(posixpath.dirname(item.file_name), unquote(src)))
                key = prefix + name
                if key not in draft.assets:
                    draft.warnings.append('EPUB 缺少图片：' + name)
                return key
            blocks = _html_blocks(soup.body or soup, resolve_image)
            if blocks:
                ordinal_match = re.fullmatch(r'chap_(\d+)\.xhtml', filename)
                ordinal = int(ordinal_match[1]) - 1 if ordinal_match else len(draft.chapters)
                draft.chapters.append(dict(title=title, ordinal=ordinal, blocks=blocks))
    except Exception as exc:
        raise ValueError('EPUB 损坏或无法解析：' + str(exc)) from exc
    return draft


def scan_import(paths, encoding='utf-8-sig'):
    """Return independent drafts and errors so one bad book doesn't hide the rest."""
    candidates, errors, seen = [], [], set()
    def discover(path):
        path = Path(path).resolve()
        if path in seen:
            return
        seen.add(path)
        if path.is_dir():
            if any(re.match(r'^\d+_.*\.(txt|md)$', p.name, re.I) for p in path.iterdir() if p.is_file()):
                candidates.append(path)
            else:
                for child in sorted(path.iterdir()):
                    if not child.name.startswith('.') and not child.is_symlink():
                        discover(child)
        elif path.suffix.lower() in ('.txt', '.md', '.epub'):
            candidates.append(path)
    for path in paths:
        try:
            discover(path)
        except OSError as exc:
            errors.append(str(exc))
    drafts = []
    for path in candidates:
        try:
            draft = _parse_folder(path, encoding) if path.is_dir() else (
                _parse_epub(path) if path.suffix.lower() == '.epub' else _parse_text(path, encoding))
            if not draft.chapters or not any(c['blocks'] for c in draft.chapters):
                raise ValueError('没有可导入的章节正文')
            # Historical downloader error placeholders are not valid book content.
            for chapter in draft.chapters:
                text = plain_text(chapter['blocks']).strip()
                if text.startswith('获取章节出错:') or text == '未找到内容或内容被锁定（VIP章节）。':
                    chapter['error'] = '原文件包含下载错误提示，未作为正文导入'
                    draft.warnings.append(chapter['title'] + '：原下载失败')
            drafts.append(draft)
        except Exception as exc:
            errors.append(str(path) + '：' + str(exc))
    return drafts, errors


def import_draft(store, draft, allow_single=False):
    if draft.needs_single_chapter and not allow_single:
        raise ValueError('请先明确选择作为单章导入')
    existing = store.find_source('local', draft.fingerprint)
    if existing:
        return existing['id'], False
    # Stage binary resources first, then atomically publish all relational content.
    staged = {}
    folder = store.root / 'assets'
    folder.mkdir(exist_ok=True)
    for url, data in draft.assets.items():
        content_hash = digest(data)
        target = folder / content_hash
        if not target.exists():
            temp = folder / (uuid.uuid4().hex + '.tmp')
            try:
                with temp.open('wb') as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
        staged[url] = ('assets/' + content_hash, content_hash)
    book_id, now = str(uuid.uuid4()), time.time()
    with store.transaction() as conn:
        conn.execute('BEGIN IMMEDIATE')
        # A second import may have committed while assets were being staged.
        existing = conn.execute("SELECT id FROM books WHERE source='local' AND source_id=?", (draft.fingerprint,)).fetchone()
        if existing:
            return existing[0], False
        conn.execute('INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?)',
                     (book_id, 'local', draft.fingerprint, None, draft.title, draft.author,
                      draft.introduction, draft.cover_url, now))
        for index, chapter in enumerate(draft.chapters):
            blocks, error = chapter['blocks'], chapter.get('error', '')
            conn.execute("""INSERT INTO chapters
                (id,book_id,source_id,ordinal,title,blocks_json,text,content_hash,status,error,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (str(uuid.uuid4()), book_id, str(index), chapter['ordinal'],
                chapter['title'], None if error else encoded(blocks), None if error else plain_text(blocks),
                None if error else digest(encoded(blocks)), 'error' if error else 'ready', error, now))
        refs = {draft.cover_url} | {b['data'] for c in draft.chapters for b in c['blocks'] if b['type'] == 'image'}
        for url in refs - {''}:
            path, content_hash = staged.get(url, (None, None))
            conn.execute('INSERT INTO assets VALUES(?,?,?,?,?,?,?)',
                         (str(uuid.uuid4()), book_id, url, path, content_hash,
                          'ready' if path else 'error', '' if path else '原文件未包含图片数据'))
    return book_id, True
