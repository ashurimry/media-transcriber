"""Languages offered for transcription.

Whisper supports ~99 languages; this is a curated subset of the most common ones so the UI
dropdown stays usable. Quality varies a lot by language and model size (small models are much
weaker outside English/Spanish/French/German...), so ``auto`` is offered but not guaranteed.
"""

from app.errors import UnsupportedLanguageError

AUTO = "auto"

LANGUAGES: dict[str, str] = {
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "ru": "Russian",
    "uk": "Ukrainian",
    "pl": "Polish",
    "cs": "Czech",
    "tr": "Turkish",
    "ar": "Arabic",
    "he": "Hebrew",
    "hi": "Hindi",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "sv": "Swedish",
    "da": "Danish",
    "fi": "Finnish",
    "no": "Norwegian",
    "el": "Greek",
    "ro": "Romanian",
    "hu": "Hungarian",
    "id": "Indonesian",
    "vi": "Vietnamese",
    "th": "Thai",
}


def resolve_language(requested: str | None, default: str) -> str:
    """The language to store for a new upload: the user's choice, else the server default.

    Raises ``UnsupportedLanguageError`` for a user-supplied code we do not offer. The server
    default is operator-configured, so it is trusted as-is.
    """
    if requested is None or not requested.strip():
        return default.strip().lower() or AUTO
    code = requested.strip().lower()
    if code != AUTO and code not in LANGUAGES:
        raise UnsupportedLanguageError(
            f"Unsupported language '{requested}'. Use 'auto' or one of: {', '.join(LANGUAGES)}."
        )
    return code


def to_whisper_language(code: str) -> str | None:
    """Whisper wants ``None`` (not 'auto') to detect the language itself."""
    return None if code == AUTO else code
