import csv
import logging
import os
import re
import unicodedata
from functools import lru_cache

from config import STATIC_DATA_PATH

logger = logging.getLogger(__name__)
SONG_DB_PATH = STATIC_DATA_PATH / "song.csv"

# Shortest partial guess accepted. Counted AFTER normalize(), so spaces and punctuation
# don't count towards it: "e  " is 1 character, "t h e" is 3.
MIN_PARTIAL_LEN = 3


def _fold_unicode(text: str) -> str:
    """NFKD-normalize Unicode and drop combining marks (e.g. `"Ángel"` -> `"Angel"`)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


@lru_cache(maxsize=2048)
def normalize(text: str) -> str:
    """Unicode-fold, strip non-alphanumerics, and lowercase for guess/title matching."""
    return re.sub(r"[^a-zA-Z0-9]", "", _fold_unicode(text)).lower()


def is_correct_guess(raw_guess: str, norm_targets: list[str]) -> bool:
    """Return True if *raw_guess* matches any normalized target exactly or as a >=MIN_PARTIAL_LEN substring."""
    ng = normalize(raw_guess)
    if not ng:
        return False
    for target in norm_targets:
        if ng == target:
            return True
        if len(ng) >= MIN_PARTIAL_LEN and ng in target:
            return True
    return False


class MusicQuizDB:
    _instance = None

    def __init__(self) -> None:
        self._db: dict[str, dict] = {}
        self.last_error: str | None = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = cls()
            cls._instance.load_db()
        return cls._instance

    @classmethod
    def reload(cls):
        if cls._instance is None:
            cls._instance = cls()
        cls._instance.load_db()
        return cls._instance

    def load_db(self) -> None:
        """Load song.csv into _db keyed by song index (as string)."""
        if not SONG_DB_PATH.exists():
            self.last_error = f"File không tồn tại: {SONG_DB_PATH}"
            logger.warning("MusicQuizDB: song.csv not found at %s", SONG_DB_PATH)
            return

        try:
            with open(SONG_DB_PATH, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
        except (OSError, UnicodeDecodeError, csv.Error) as e:
            self.last_error = f"Lỗi đọc song.csv: {e}"
            logger.error("MusicQuizDB: Failed to load song.csv: %s", e)
            return

        self.last_error = None

        if not rows:
            self._db = {}
            return

        start = 1 if rows[0] and rows[0][0].strip().lower() == "index" else 0

        db: dict[str, dict] = {}
        for row in rows[start:]:
            if not row or not row[0].strip():
                continue
            idx = row[0].strip()
            title_jp = row[1].strip() or None if len(row) > 1 else None
            title_en = row[2].strip() or None if len(row) > 2 else None
            romaji = row[7].strip() or None if len(row) > 7 else None
            raw_comm = row[8].strip() if len(row) > 8 else ""
            is_comm = raw_comm.lower() in ("true", "1", "yes")
            db[idx] = {
                "title_en": title_en,
                "romaji_title": romaji,
                "title_jp": title_jp,
                "is_comm": is_comm,
            }

        self._db = db
        logger.info("MusicQuizDB: Loaded %d songs from song.csv", len(db))

    def get_song_info(self, filename: str) -> dict:
        idx = os.path.splitext(os.path.basename(filename))[0]
        return self._db.get(
            idx, {"title_en": None, "romaji_title": None, "title_jp": idx, "is_comm": False}
        )

    def is_commission(self, filename_or_id: str | int) -> bool:
        idx = os.path.splitext(os.path.basename(str(filename_or_id)))[0]
        return bool(self._db.get(idx, {}).get("is_comm", False))

    def get_commission_ids(self) -> set[str]:
        return {idx for idx, info in self._db.items() if info.get("is_comm")}

    @staticmethod
    def build_display_answer(info: dict) -> str:
        parts = []
        if info.get("title_en"):
            parts.append(info["title_en"])
        if info.get("romaji_title") and info["romaji_title"] != info.get("title_en"):
            parts.append(info["romaji_title"])
        if not parts:
            parts.append(info.get("title_jp") or "???")
        return " / ".join(parts)

    @staticmethod
    def build_norm_targets(info: dict) -> list[str]:
        targets = []
        if info.get("title_en"):
            targets.append(normalize(info["title_en"]))
        if info.get("romaji_title"):
            targets.append(normalize(info["romaji_title"]))
        return [t for t in targets if t]

    @staticmethod
    def build_reveal(info: dict) -> str:
        title = info.get("title_en") or info.get("title_jp") or "???"
        return f"**{title}**"
