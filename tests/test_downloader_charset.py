from collections import Counter

from downloader import FanqieDownloader


def test_charset_length_and_no_unexpected_duplicates():
    downloader = FanqieDownloader()
    assert len(downloader.charset) == downloader.code_end - downloader.code_start + 1

    duplicates = {
        ch: count
        for ch, count in Counter(downloader.charset).items()
        if ch != '?' and count > 1
    }
    assert duplicates == {}


def test_fixed_character_mappings():
    downloader = FanqieDownloader()

    assert downloader.decode_char(0xE40A) == '直'
    assert downloader.decode_char(0xE500) == '已'
    assert downloader.decode_char(0xE534) == '己'
    assert downloader.decode_char(0xE515) == '西'
    assert downloader.decode_char(0xE551) == '四'

    sample = ''.join([
        chr(0xE40A), '接',
        chr(0xE500), '经',
        '自', chr(0xE534),
        '东', chr(0xE515),
        '第', chr(0xE551),
    ])
    assert downloader.decode_text(sample) == '直接已经自己东西第四'
