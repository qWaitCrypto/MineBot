"""Shared local o200k tokenizer, with bounded download for request accounting."""

from __future__ import annotations

import hashlib
import os
import tempfile
from functools import lru_cache
from pathlib import Path
from urllib.request import urlopen
from uuid import uuid4

import tiktoken

_ASSET = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
_DIGEST = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"


@lru_cache(maxsize=1)
def _open_local(cache_dir: str):
    if not cache_dir:
        return None
    cached = Path(cache_dir) / hashlib.sha1(_ASSET.encode()).hexdigest()
    if cached.is_file() and hashlib.sha256(cached.read_bytes()).hexdigest() == _DIGEST:
        return tiktoken.get_encoding("o200k_base")
    return None


def encoding(_model: str = "", *, download: bool = True):
    cache_dir = os.environ.get("TIKTOKEN_CACHE_DIR", os.environ.get("DATA_GYM_CACHE_DIR",
        str(Path(tempfile.gettempdir()) / "data-gym-cache")))
    tokenizer = _open_local(cache_dir)
    if tokenizer is not None or not download:
        return tokenizer
    if not cache_dir:
        raise RuntimeError("Token counting needs an enabled TIKTOKEN_CACHE_DIR")
    with urlopen(_ASSET, timeout=10) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != _DIGEST:
        raise RuntimeError("Tokenizer asset failed its SHA256 check")
    cached = Path(cache_dir) / hashlib.sha1(_ASSET.encode()).hexdigest()
    cached.parent.mkdir(parents=True, exist_ok=True)
    temporary = cached.with_suffix("." + uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(cached)
    finally:
        temporary.unlink(missing_ok=True)
    _open_local.cache_clear()
    return _open_local(cache_dir)
