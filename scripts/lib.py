"""Shared helpers. Standard library only, so the publisher runs without installing anything."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
POSTS_FILE = ROOT / "content" / "posts.json"
STATE_FILE = ROOT / "content" / "state.json"
CONFIG_FILE = ROOT / "config.json"
RENDERED = ROOT / "rendered"

MAX_SLIDES = 10          # Instagram API carousel limit
MAX_CAPTION = 2200       # Instagram caption limit
MAX_HASHTAGS = 5         # Instagram per-post hashtag limit (Dec 2025)
MAX_MENTIONS = 20
MAX_ALT = 600


def load_json(path: Path, default=None):
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def load_config() -> dict:
    return load_json(CONFIG_FILE, {})


def load_posts() -> list[dict]:
    data = load_json(POSTS_FILE, {"posts": []})
    return data["posts"]


def load_state() -> dict:
    return load_json(STATE_FILE, {"posts": {}})


def today(cfg: dict) -> dt.date:
    return dt.datetime.now(ZoneInfo(cfg.get("timezone", "America/New_York"))).date()


def parse_date(s: str | None) -> dt.date | None:
    return dt.date.fromisoformat(s) if s else None


_MARKUP = [
    (re.compile(r"==(.+?)=="), r"\1"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"\[([^\]]+)\]"), r"\1"),
]


def plain(text: str | None) -> str:
    """Strip the slide markup (==highlight==, **bold**, [placeholder]) for alt text and checks."""
    if not text:
        return ""
    for rx, rep in _MARKUP:
        text = rx.sub(rep, text)
    text = re.sub(r"^\s*-\s+", "", text, flags=re.M)
    return re.sub(r"\s+", " ", text).strip()


def cta_for(slide: dict, cfg: dict) -> dict:
    """Merge a cta slide with the defaults for its keyword in config.json."""
    base = dict(cfg.get("ctas", {}).get(slide.get("keyword", "TIMELINE"), {}))
    base.update({k: v for k, v in slide.items() if v not in (None, "")})
    return base


def slide_text(slide: dict, cfg: dict) -> str:
    t = slide.get("type")
    if t == "cta":
        slide = cta_for(slide, cfg)
        parts = [slide.get("title"), slide.get("sub"), slide.get("send_line"), slide.get("save_line")]
    elif t == "template":
        parts = [slide.get("title"), ("Subject: " + slide["subject"]) if slide.get("subject") else None,
                 slide.get("mail"), slide.get("note")]
    elif t in ("compare",):
        rows = [f"{slide.get('left_label', 'Weak')}: {a}. {slide.get('right_label', 'Strong')}: {b}."
                for a, b in slide.get("rows", [])]
        parts = [slide.get("title"), *rows, slide.get("note")]
    elif t in ("timeline", "table"):
        rows = [" - ".join(r) for r in slide.get("rows", [])]
        parts = [slide.get("title"), *rows, slide.get("note")]
    else:
        parts = [slide.get("kicker") if t == "cover" else None, slide.get("num"),
                 slide.get("title"), slide.get("sub"), slide.get("body"), slide.get("note")]
    return " ".join(plain(p) for p in parts if p)


def alt_texts(post: dict, cfg: dict) -> list[str]:
    n = len(post["slides"])
    out = []
    for i, s in enumerate(post["slides"], 1):
        txt = f"Slide {i} of {n}. " + slide_text(s, cfg)
        out.append(txt if len(txt) <= MAX_ALT else txt[: MAX_ALT - 1].rsplit(" ", 1)[0] + "…")
    return out


def full_caption(post: dict) -> str:
    tags = " ".join(post.get("hashtags", []))
    return post["caption"].rstrip() + ("\n\n" + tags if tags else "")


def validate(post: dict, cfg: dict) -> list[str]:
    errs = []
    pid = post.get("id", "?")
    slides = post.get("slides", [])
    if not 1 <= len(slides) <= MAX_SLIDES:
        errs.append(f"{pid}: {len(slides)} slides (Instagram allows 1 to {MAX_SLIDES})")
    for i, s in enumerate(slides, 1):
        if s.get("type") not in {"cover", "point", "template", "compare", "timeline", "table", "cta"}:
            errs.append(f"{pid}: slide {i} has unknown type {s.get('type')!r}")
    cap = full_caption(post)
    if len(cap) > MAX_CAPTION:
        errs.append(f"{pid}: caption is {len(cap)} characters (max {MAX_CAPTION})")
    tags = post.get("hashtags", [])
    if len(tags) > MAX_HASHTAGS:
        errs.append(f"{pid}: {len(tags)} hashtags (Instagram allows {MAX_HASHTAGS})")
    if any(not t.startswith("#") or " " in t for t in tags):
        errs.append(f"{pid}: hashtags must start with # and contain no spaces")
    inline_tags = re.findall(r"(?<![\w&])#[A-Za-z]\w*", post.get("caption", ""))
    if inline_tags:
        errs.append(f"{pid}: put hashtags in the hashtags list, not the caption ({inline_tags})")
    if len(re.findall(r"(?<!\w)@\w", cap)) > MAX_MENTIONS:
        errs.append(f"{pid}: too many @mentions")
    for key in ("date", "expires"):
        try:
            parse_date(post.get(key))
        except ValueError:
            errs.append(f"{pid}: {key} must be YYYY-MM-DD")
    return errs
