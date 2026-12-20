"""Render every post in content/posts.json to 1080x1350 JPEG slides in rendered/<id>/.

Usage:
  python scripts/render.py                 # render posts whose content or design changed
  python scripts/render.py --only p03,p07  # just these
  python scripts/render.py --force         # everything
  python scripts/render.py --sheet sheet.png   # also write a contact sheet of the covers

Needs: pip install jinja2 playwright ; Google Chrome (preinstalled on GitHub runners) or `playwright install chromium`.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import tempfile
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import RENDERED, ROOT, alt_texts, cta_for, load_config, load_posts, save_json, validate  # noqa: E402

BRAND = ROOT / "brand"


# ---------- tiny markup: ==highlight==  **bold**  "- " bullets  blank line = new paragraph ----------
def inline(s: str) -> str:
    s = html.escape(s, quote=False)
    s = re.sub(r"==(.+?)==", r"<mark>\1</mark>", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    return s


def blocks(text: str) -> str:
    out = []
    for para in re.split(r"\n\s*\n", text.strip()):
        lines = [ln.rstrip() for ln in para.split("\n") if ln.strip()]
        if lines and all(ln.lstrip().startswith("- ") for ln in lines):
            out.append("<ul>" + "".join(f"<li>{inline(ln.lstrip()[2:])}</li>" for ln in lines) + "</ul>")
        else:
            out.append("<p>" + "<br>".join(inline(ln) for ln in lines) + "</p>")
    return "".join(out)


def mail(text: str) -> str:
    s = html.escape(text.strip("\n"), quote=False)
    s = re.sub(r"\[([^\]]+)\]", r'<span class="ph">\1</span>', s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    return s


def M(fn, v):
    return Markup(fn(v)) if v else None


def prepare(post: dict, cfg: dict) -> list[dict]:
    slides = []
    for raw in post["slides"]:
        s = cta_for(raw, cfg) if raw.get("type") == "cta" else dict(raw)
        t = s["type"]
        s["theme"] = s.get("theme") or ("dark" if t in ("cover", "cta") else "light")
        s["title_html"] = M(inline, s.get("title"))
        s["sub_html"] = M(inline, s.get("sub"))
        s["body_html"] = M(blocks, s.get("body"))
        s["note_html"] = M(inline, s.get("note"))
        s["subject_html"] = M(inline, s.get("subject"))
        s["mail_html"] = M(mail, s.get("mail"))
        if t in ("compare", "timeline", "table"):
            s["rows_html"] = [[Markup(inline(c)) for c in row] for row in s.get("rows", [])]
        if t == "compare":
            s.setdefault("left_label", "Weak")
            s.setdefault("right_label", "Strong")
        if t == "cover":
            s["top_right"] = post.get("pillar", "")
        if t == "cta":
            s["top_right"] = "Last slide"
        slides.append(s)
    return slides


def design_fingerprint() -> str:
    h = hashlib.sha256()
    for p in sorted(BRAND.rglob("*")):
        if p.is_file():
            h.update(p.name.encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def post_hash(post: dict, cfg: dict, design: str) -> str:
    payload = {
        "slides": post["slides"],
        "pillar": post.get("pillar"),
        "ctas": cfg.get("ctas"),
        "handle": cfg.get("handle"),
        "design": design,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def launch(pw):
    last = None
    for kwargs in ({"channel": "chrome"}, {"executable_path": "/usr/bin/google-chrome"}, {}):
        try:
            return pw.chromium.launch(**kwargs)
        except Exception as e:  # try the next way to find a browser
            last = e
    raise SystemExit(f"Could not start a browser: {last}\nInstall Chrome, or run: playwright install chromium")


def render(posts: list[dict], cfg: dict, force: bool = False) -> list[str]:
    from playwright.sync_api import sync_playwright

    env = Environment(loader=FileSystemLoader(str(BRAND)), autoescape=True)
    tpl = env.get_template("template.html.j2")
    design = design_fingerprint()
    warnings: list[str] = []

    todo = []
    for post in posts:
        h = post_hash(post, cfg, design)
        manifest = RENDERED / post["id"] / "manifest.json"
        if not force and manifest.exists():
            old = json.loads(manifest.read_text())
            files_ok = all((RENDERED / post["id"] / s["file"]).exists() for s in old.get("slides", []))
            if old.get("hash") == h and files_ok and len(old.get("slides", [])) == len(post["slides"]):
                continue
        todo.append((post, h))
    if not todo:
        print("Nothing to render: every post is up to date.")
        return warnings

    with sync_playwright() as pw, tempfile.TemporaryDirectory() as tmp:
        browser = launch(pw)
        page = browser.new_page(viewport={"width": 1080, "height": 1350}, device_scale_factor=1)
        for post, h in todo:
            slides = prepare(post, cfg)
            page_html = tpl.render(post=post, slides=slides, handle=cfg["handle"],
                                   base_href=BRAND.as_uri() + "/")
            f = Path(tmp) / f"{post['id']}.html"
            f.write_text(page_html, encoding="utf-8")
            page.goto(f.as_uri())
            page.wait_for_function("document.body.dataset.ready === '1'", timeout=30000)
            out_dir = RENDERED / post["id"]
            out_dir.mkdir(parents=True, exist_ok=True)
            for old in out_dir.glob("*.jpg"):
                old.unlink()
            alts = alt_texts(post, cfg)
            entries = []
            for i in range(1, len(slides) + 1):
                el = page.locator(f"#s{i}")
                name = f"{i:02d}.jpg"
                el.screenshot(path=str(out_dir / name), type="jpeg", quality=90)
                scale = float(el.get_attribute("data-scale") or 1)
                overflow = el.get_attribute("data-overflow") == "1"
                if overflow:
                    warnings.append(f"{post['id']} slide {i}: text still overflows at smallest size. Cut words.")
                elif scale < 0.8:
                    warnings.append(f"{post['id']} slide {i}: shrunk to {scale:.0%} to fit. Consider trimming.")
                entries.append({"file": name, "alt": alts[i - 1], "scale": scale})
            save_json(out_dir / "manifest.json", {"id": post["id"], "hash": h, "slides": entries})
            print(f"rendered {post['id']}: {len(entries)} slides")
        browser.close()
    return warnings


def contact_sheet(posts: list[dict], out: Path, cols: int = 3, width: int = 360) -> None:
    """Profile-grid style preview of the covers, in posting order (newest first, like Instagram)."""
    from PIL import Image

    covers = [RENDERED / p["id"] / "01.jpg" for p in reversed(posts)]
    covers = [c for c in covers if c.exists()]
    h = int(width * 1350 / 1080)
    rows = (len(covers) + cols - 1) // cols
    gap = 6
    sheet = Image.new("RGB", (cols * width + (cols - 1) * gap, rows * h + (rows - 1) * gap), "white")
    for i, c in enumerate(covers):
        im = Image.open(c).convert("RGB").resize((width, h), Image.LANCZOS)
        sheet.paste(im, ((i % cols) * (width + gap), (i // cols) * (h + gap)))
    sheet.save(out, quality=88)
    print(f"contact sheet: {out}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="comma-separated post ids")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--sheet", help="write a cover contact sheet to this path")
    args = ap.parse_args()

    cfg = load_config()
    posts = load_posts()
    errors = [e for p in posts for e in validate(p, cfg)]
    if errors:
        print("Fix these before rendering:\n  " + "\n  ".join(errors))
        sys.exit(1)
    if args.only:
        wanted = set(args.only.split(","))
        posts_to_render = [p for p in posts if p["id"] in wanted]
    else:
        posts_to_render = posts
    warnings = render(posts_to_render, cfg, force=args.force)
    for w in warnings:
        print("warning:", w)
    if args.sheet:
        contact_sheet(posts, Path(args.sheet))


if __name__ == "__main__":
    main()
