"""EPUB read-aloud marks: stable locators for TTS page-turn sync."""
from .core import build_marks, segment_utterances, EpubBook, open_epub

__all__ = ["build_marks", "segment_utterances", "EpubBook", "open_epub"]
__version__ = "0.1.0"
