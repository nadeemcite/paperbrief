"""Language detection (local, no model call)."""

from __future__ import annotations

from langdetect import DetectorFactory, LangDetectException, detect_langs

DetectorFactory.seed = 0  # deterministic

LANGUAGE_NAMES = {
    "en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
    "pt": "Portuguese", "nl": "Dutch", "sv": "Swedish", "no": "Norwegian", "da": "Danish",
    "fi": "Finnish", "pl": "Polish", "cs": "Czech", "ru": "Russian", "uk": "Ukrainian",
    "tr": "Turkish", "ar": "Arabic", "he": "Hebrew", "fa": "Persian", "hi": "Hindi",
    "bn": "Bengali", "ur": "Urdu", "th": "Thai", "vi": "Vietnamese", "id": "Indonesian",
    "ms": "Malay", "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "el": "Greek",
    "hu": "Hungarian", "ro": "Romanian",
}  # fmt: skip

SAMPLE_CHARS = 8000


def language_name(code: str | None) -> str:
    return LANGUAGE_NAMES.get((code or "en").lower(), code or "English")


def detect_language(pages: list[str]) -> str:
    """Return a two-letter code. Unsure or too little text counts as English (no translation)."""
    body = [p for p in pages if len(p) > 200] or pages
    if not body:
        return "en"
    # Sample from the middle of the paper: first pages carry names and addresses.
    start = len(body) // 3
    text = " ".join(body[start:] + body[:start])[:SAMPLE_CHARS]
    if len(text.strip()) < 80:
        return "en"
    try:
        best = detect_langs(text)[0]
    except LangDetectException:
        return "en"
    if best.prob < 0.6:
        return "en"
    code = best.lang.lower()
    return "zh" if code.startswith("zh") else code
