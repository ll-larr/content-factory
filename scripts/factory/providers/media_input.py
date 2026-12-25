"""Параметры чтения локальных медиа для панели и процесса WanGP."""
from __future__ import annotations

from os import SEEK_CUR
from pathlib import Path
from typing import BinaryIO


IMAGE_FORMATS = {".jpg": "jpeg_pipe", ".jpeg": "jpeg_pipe", ".png": "png_pipe", ".webp": "webp_pipe"}
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _static_png(file: BinaryIO) -> bool:
    file.seek(len(_PNG_SIGNATURE))
    while len(header := file.read(8)) == 8:
        chunk = header[4:]
        if chunk == b"IDAT":
            return True
        if chunk in (b"acTL", b"IEND"):
            return False
        file.seek(int.from_bytes(header[:4], "big") + 4, SEEK_CUR)  # данные и CRC
    return False


def _matches_image(path: Path, demuxer: str) -> bool:
    with path.open("rb") as file:
        header = file.read(21)
        if demuxer == "jpeg_pipe":
            return header.startswith(b"\xff\xd8\xff")
        if demuxer == "png_pipe":
            return header.startswith(_PNG_SIGNATURE) and _static_png(file)
        animated = header[12:16] == b"VP8X" and len(header) == 21 and header[20] & 2
        return header.startswith(b"RIFF") and header[8:12] == b"WEBP" and not animated


def local_input_options(path: Path, demuxers: str) -> list[str]:
    options = ["-protocol_whitelist", "file", "-format_whitelist", demuxers]
    if demuxers not in IMAGE_FORMATS.values():
        return options
    try:
        if not _matches_image(path, demuxers):
            raise ValueError("Содержимое не соответствует формату статичного изображения")
    except OSError as exc:
        raise ValueError("Не удалось прочитать заголовок изображения") from exc
    # FFmpeg может принять отдельное изображение за последовательность image2.
    return [*options, "-f", demuxers]
