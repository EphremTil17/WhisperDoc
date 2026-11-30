import re

from logging_config import log


class Sanitizer:
    """
    Principal-level output sanitizer for the WhisperDoc backend.

    Prevents Reflected Terminal Injection by neutralizing ANSI escape
    sequences and control characters that could be hallucinated by the model
    or embedded in malicious audio. Printable Unicode (accents, symbols,
    typographic punctuation) is preserved: it cannot drive a terminal, and
    stripping it corrupts dictated text.
    """

    # C0 controls (except \t \n \r), DEL, and C1 controls. ESC (\x1b) and the
    # 8-bit CSI introducer (\x9b) are covered, so any escape sequence the ANSI
    # pattern below misses is still rendered inert.
    # Also invisible Unicode format characters no speech model emits honestly:
    # bidi marks, embeddings, overrides and isolates (U+061C, U+200E-F,
    # U+202A-E, U+2066-9: "Trojan Source" reordering of pasted text), the BOM
    # / zero-width no-break space (U+FEFF) and tag characters (U+E0000-7F,
    # invisible ASCII that can smuggle instructions into an LLM rewrite).
    # ZWJ and ZWNJ (U+200C-D) stay: real scripts and emoji need them.
    CONTROL_CHAR_REGEX = re.compile(
        "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
    )
    # The tag characters are deleted by table, not in the class above, whose
    # astral range static analysers misread as UTF-16 surrogates.
    TAG_CHARS = dict.fromkeys(range(0xE0000, 0xE0080))
    # The line and paragraph separators (U+2028-9), which some editors and
    # shells treat as newlines, become spaces so the words around them stay apart.
    SEPARATOR_REGEX = re.compile("[\u2028\u2029]")

    # Comprehensive ANSI stripper covering CSI and OSC
    ANSI_ESCAPE_REGEX = re.compile(r"\x1b\[[0-9;]*[mGKH]|\x1b]0;[^\x07]*\x07")

    @classmethod
    def sanitize(cls, text: str) -> str:
        """
        Neutralizes all non-printable or suspicious characters from transcription results.
        """
        if not text:
            return ""

        # 1. Strip ANSI escape sequences, 2. turn separators into spaces,
        # 3. remove remaining control and tag characters, 4. trim.
        cleaned = cls.ANSI_ESCAPE_REGEX.sub("", text)
        cleaned = cls.SEPARATOR_REGEX.sub(" ", cleaned)
        cleaned = cls.CONTROL_CHAR_REGEX.sub("", cleaned)
        cleaned = cleaned.translate(cls.TAG_CHARS).strip()

        if cleaned != text:
            log.debug(
                "Sanitizer neutralized control sequences in transcription output."
            )

        return cleaned
