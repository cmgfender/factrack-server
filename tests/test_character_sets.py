"""A subtitle file is served in the character set it is read in."""

import pytest

from factrack import media
from factrack.srt import read_srt


@pytest.mark.parametrize("enc", ["utf-16-le", "utf-16-be", "utf-16", "utf-8", "utf-32-le", "cp1252"])
def test_the_character_set_served_is_the_one_the_file_is_read_in(tmp_path, enc):
    """Dense Japanese in UTF-16 without a mark was read right and served as Windows-1252."""
    said = "Café" if enc == "cp1252" else "これは長い日本語の字幕です" * 12
    path = tmp_path / "Film.ja.srt"
    path.write_bytes(f"1\n00:00:01,000 --> 00:00:03,000\n{said}\n".encode(enc))
    assert said in path.read_bytes().decode(media.text_charset(path))
    assert read_srt(path)[0].text == said
