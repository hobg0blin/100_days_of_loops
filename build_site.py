#!/usr/bin/env python3
"""
build_site.py — generate a self-contained static gallery of 100 Days of Loops
into ./docs.

For each day folder it collects the "best" media:
  - graphviz .txt/.tx   -> rendered to crisp .svg (with fix-ups for UTF-16 /
                           missing `digraph{}` wrappers)
  - generative art .svg -> copied as-is
  - .MOV                -> transcoded to web-friendly .mp4
  - .mp4 / .webm / .gif -> copied (gif only when no other video exists)
  - .png / .jpg         -> copied (redundant graphviz renders skipped)
  - .py                 -> shown as source code in the detail modal

Requires: graphviz (`dot`), ffmpeg, python packages cairosvg + pillow.
The aesthetic is deliberately plain "raw HTML" (Times New Roman, minimal CSS).
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DOCS = ROOT / "docs"
ASSETS = DOCS / "assets"
MOVCACHE = ROOT / ".movcache"   # transcoded MOVs survive asset rebuilds
THUMB_W = 640
REPO = "hobg0blin/100_days_of_loops"
BRANCH = "main"
GH = f"https://github.com/{REPO}/blob/{BRANCH}"

DAY_RE = re.compile(r"^\d{3}_")

# ---------------------------------------------------------------- helpers ----

def prettify(name: str) -> str:
    """003_recursive_thought_loop -> 'Recursive Thought Loop'."""
    body = re.sub(r"^\d{3}_", "", name)
    body = body.replace("_", " ").strip()
    # keep a few acronyms upper
    words = []
    for w in body.split():
        if w.upper() in {"OODA", "DST", "10PRINT", "10PLOT"}:
            words.append(w.upper())
        else:
            words.append(w[:1].upper() + w[1:])
    return " ".join(words)


def day_number(name: str) -> str:
    return name[:3]


def read_text_any_encoding(path: Path) -> str:
    raw = path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def looks_like_graphviz(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    if re.search(r"^\s*(strict\s+)?(di)?graph\b", t):
        return True
    # fragment of node/edge statements?
    if re.search(r"->|\[label=|\[shape=", t):
        return True
    return False


def render_graphviz(src: Path, out_svg: Path) -> bool:
    """Render a (possibly imperfect) graphviz source to SVG. Returns success."""
    text = read_text_any_encoding(src)
    if not looks_like_graphviz(text):
        return False
    # wrap bare fragments that lack a graph declaration
    if not re.search(r"^\s*(strict\s+)?(di)?graph\b", text.strip(), re.M):
        text = "digraph G {\n" + text + "\n}\n"
    try:
        proc = subprocess.run(
            ["dot", "-Tsvg"], input=text.encode("utf-8"),
            capture_output=True, timeout=60,
        )
    except Exception:
        return False
    if proc.returncode != 0 or not proc.stdout.strip():
        return False
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    out_svg.write_bytes(proc.stdout)
    return True


def graphviz_label(src: Path) -> str | None:
    """Pull a 'Fig. N ...' graph label to use as a caption, if present."""
    text = read_text_any_encoding(src)
    for m in re.finditer(r'label\s*=\s*"((?:[^"\\]|\\.)*)"', text):
        val = m.group(1)
        if "Fig" in val:
            return val.replace("\\n", " ").replace("\\", "").strip()
    return None


def make_thumb(src: Path, out_jpg: Path) -> bool:
    """Create a small jpg thumbnail from svg / image / video."""
    from PIL import Image
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    ext = src.suffix.lower()
    try:
        if ext == ".svg":
            import cairosvg
            tmp = out_jpg.with_suffix(".png")
            cairosvg.svg2png(url=str(src), write_to=str(tmp), output_width=THUMB_W)
            im = Image.open(tmp).convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            bg.convert("RGB").save(out_jpg, "JPEG", quality=82)
            tmp.unlink(missing_ok=True)
            return True
        if ext in (".png", ".jpg", ".jpeg", ".gif"):
            im = Image.open(src)
            im.seek(0) if ext == ".gif" else None
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            im = bg.convert("RGB")
            im.thumbnail((THUMB_W, THUMB_W * 2))
            im.save(out_jpg, "JPEG", quality=82)
            return True
        if ext in (".mp4", ".webm", ".mov"):
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(src), "-frames:v", "1",
                 "-vf", f"scale={THUMB_W}:-1", str(out_jpg)],
                capture_output=True, timeout=120,
            )
            return out_jpg.exists()
    except Exception as e:
        print(f"  ! thumb failed for {src}: {e}", file=sys.stderr)
    return False


def transcode_mov(src: Path, out_mp4: Path) -> bool:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    if out_mp4.exists() and out_mp4.stat().st_mtime >= src.stat().st_mtime:
        return True  # cached
    proc = subprocess.run(
        ["ffmpeg", "-y", "-i", str(src),
         "-vcodec", "libx264", "-pix_fmt", "yuv420p", "-crf", "24",
         "-movflags", "+faststart", "-an",
         "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", str(out_mp4)],
        capture_output=True, timeout=600,
    )
    return proc.returncode == 0 and out_mp4.exists()


# ----------------------------------------------------------------- build -----

def build():
    if ASSETS.exists():
        shutil.rmtree(ASSETS)
    ASSETS.mkdir(parents=True)

    day_dirs = sorted(
        d for d in ROOT.iterdir() if d.is_dir() and DAY_RE.match(d.name)
    )
    days = []
    for d in day_dirs:
        num = day_number(d.name)
        title = prettify(d.name)
        out_dir = ASSETS / num
        print(f"[{num}] {title}")

        files = sorted(d.iterdir())
        media = []          # list of dicts: {type, src(rel to docs), full, caption}
        code_blocks = []    # list of {name, lang, text, url}
        notes = []
        caption = None

        # 1) graphviz sources -> svg, and remember their stems
        gv_stems = set()
        for f in files:
            if f.suffix.lower() in (".txt", ".tx"):
                text = read_text_any_encoding(f)
                if looks_like_graphviz(text):
                    out_svg = out_dir / (f.stem + ".svg")
                    if render_graphviz(f, out_svg):
                        gv_stems.add(f.stem)
                        cap = graphviz_label(f)
                        caption = caption or cap
                        media.append({
                            "type": "graphviz",
                            "src": str(out_svg.relative_to(DOCS)),
                            "caption": cap or "",
                        })
                        code_blocks.append({
                            "name": f.name, "lang": "dot",
                            "text": text.strip(),
                            "url": f"{GH}/{d.name}/{f.name}",
                        })
                        continue
                # not graphviz -> a note
                notes.append(text.strip())

        # 2) art svgs (skip timestamped duplicates and already-rendered stems)
        for f in files:
            if f.suffix.lower() != ".svg":
                continue
            if re.search(r"\.svg\.", f.name):     # e.g. sierpinski.svg.2023...svg
                continue
            dst = out_dir / f.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
            media.append({
                "type": "svg",
                "src": str(dst.relative_to(DOCS)),
                "caption": "",
            })

        # 3) video. transcode MOV; include gif only if no real video present.
        has_video = any(f.suffix.lower() in (".mp4", ".webm", ".mov") for f in files)
        for f in files:
            ext = f.suffix.lower()
            if ext in (".mp4", ".webm"):
                dst = out_dir / f.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst)
                media.append({"type": "video",
                              "src": str(dst.relative_to(DOCS)), "caption": ""})
            elif ext == ".mov":
                cached = MOVCACHE / f"{num}_{f.stem}.mp4"
                if not (cached.exists() and cached.stat().st_mtime >= f.stat().st_mtime):
                    print(f"    transcoding {f.name} -> {cached.name}")
                    transcode_mov(f, cached)
                if cached.exists():
                    dst = out_dir / (f.stem + ".mp4")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(cached, dst)
                    media.append({"type": "video",
                                  "src": str(dst.relative_to(DOCS)), "caption": ""})
            elif ext == ".gif" and not has_video:
                dst = out_dir / f.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dst)
                media.append({"type": "image",
                              "src": str(dst.relative_to(DOCS)), "caption": ""})

        # 4) raster images (skip redundant graphviz renders, *_fs thumbs, heic)
        for f in files:
            ext = f.suffix.lower()
            if ext not in (".png", ".jpg", ".jpeg"):
                continue
            stem = f.stem
            if stem in gv_stems:
                continue
            if re.search(r"_fs$", stem):
                continue
            dst = out_dir / f.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
            media.append({"type": "image",
                          "src": str(dst.relative_to(DOCS)), "caption": ""})

        # 5) python source
        for f in files:
            if f.suffix.lower() == ".py":
                code_blocks.append({
                    "name": f.name, "lang": "python",
                    "text": read_text_any_encoding(f).strip(),
                    "url": f"{GH}/{d.name}/{f.name}",
                })

        if not media and not code_blocks and not notes:
            print(f"    (skipped — no displayable content)")
            continue

        # choose a hero thumbnail: first media item that rasterizes, else fall
        # back to any raster image in the source folder (handles e.g. graphviz
        # SVGs too large for cairo).
        thumb_rel = None
        t = out_dir / "_thumb.jpg"
        for m in media:
            if make_thumb(DOCS / m["src"], t):
                thumb_rel = str(t.relative_to(DOCS))
                break
        if not thumb_rel:
            for f in files:
                if f.suffix.lower() in (".png", ".jpg", ".jpeg") and make_thumb(f, t):
                    thumb_rel = str(t.relative_to(DOCS))
                    break

        days.append({
            "num": num,
            "title": title,
            "caption": caption or "",
            "notes": notes,
            "media": media,
            "code": code_blocks,
            "thumb": thumb_rel,
            "url": f"https://github.com/{REPO}/tree/{BRANCH}/{d.name}",
        })

    write_index(days)
    print(f"\nDone. {len(days)} days written to {DOCS}/index.html")


# ------------------------------------------------------------------ html -----

PAGE_CSS = """
body { font-family: 'Times New Roman', Times, serif; max-width: 60em;
       margin: 2em auto; padding: 0 1em; color: #111; line-height: 1.4; }
h1 { font-weight: normal; }
a { color: #111; }
.intro { font-size: 1.05em; }
.grid { list-style: none; padding: 0; display: grid;
        grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 1.5em; }
.grid li { text-align: center; }
.grid a { text-decoration: none; display: block; }
.grid img { width: 100%; height: auto; border: 1px solid #ccc; background: #fff; }
.grid .cap { display: block; margin-top: .3em; font-size: .95em; }
.grid .num { color: #777; }
.noimg { display: flex; align-items: center; justify-content: center;
         border: 1px solid #ccc; aspect-ratio: 1 / 1; color: #999; font-style: italic; }
/* modal */
#modal { position: fixed; inset: 0; background: rgba(255,255,255,.97);
         overflow: auto; display: none; padding: 2em 1em 4em; }
#modal.open { display: block; }
#modal .box { max-width: 50em; margin: 0 auto; }
#modal img, #modal video { max-width: 100%; height: auto; border: 1px solid #ccc;
         display: block; margin: 1em auto; background: #fff; }
#modal pre { background: #f4f4f4; padding: 1em; overflow: auto; font-size: .85em;
         font-family: 'Courier New', monospace; border: 1px solid #ddd; }
#modal .close { position: fixed; top: 1em; right: 1.5em; font-size: 1.5em;
         text-decoration: none; }
.note { font-style: italic; color: #555; }
hr { border: none; border-top: 1px solid #ddd; margin: 2em 0; }
""".strip()

PAGE_JS = """
const DAYS = __DATA__;
const byNum = Object.fromEntries(DAYS.map(d => [d.num, d]));
const modal = document.getElementById('modal');
const box = document.getElementById('box');

function esc(s){const e=document.createElement('div');e.textContent=s;return e.innerHTML;}

function mediaHTML(m){
  if(m.type === 'video')
    return `<video controls loop muted playsinline src="${m.src}"></video>`;
  return `<img loading="lazy" src="${m.src}" alt="">`;
}

function open(num){
  const d = byNum[num];
  let h = `<h2>${esc(d.num)} · ${esc(d.title)}</h2>`;
  if(d.caption) h += `<p class="note">${esc(d.caption)}</p>`;
  d.notes.forEach(n => h += `<p class="note">${esc(n)}</p>`);
  d.media.forEach(m => h += mediaHTML(m));
  d.code.forEach(c => {
    h += `<p><a href="${c.url}">${esc(c.name)}</a> ↗</p>`;
    h += `<pre>${esc(c.text)}</pre>`;
  });
  h += `<p><a href="${d.url}">View this day on GitHub ↗</a></p>`;
  box.innerHTML = h;
  modal.classList.add('open');
  location.hash = num;
  window.scrollTo(0,0);
}
function close(){ modal.classList.remove('open'); history.replaceState(null,'',location.pathname); }

document.querySelectorAll('.grid a').forEach(a => {
  a.addEventListener('click', e => { e.preventDefault(); open(a.dataset.num); });
});
document.getElementById('closeBtn').addEventListener('click', e => { e.preventDefault(); close(); });
document.addEventListener('keydown', e => { if(e.key === 'Escape') close(); });
if(location.hash && byNum[location.hash.slice(1)]) open(location.hash.slice(1));
""".strip()


def write_index(days):
    cards = []
    for d in days:
        if d["thumb"]:
            img = f'<img loading="lazy" src="{html.escape(d["thumb"])}" alt="">'
        else:
            img = '<div class="noimg">code / text</div>'
        cards.append(
            f'<li><a href="#{d["num"]}" data-num="{d["num"]}">{img}'
            f'<span class="cap">{html.escape(d["title"])}</span>'
            f'<span class="num">{d["num"]}</span></a></li>'
        )
    data_json = (json.dumps(days, ensure_ascii=False)
                 .replace("</", "<\\/")          # don't close the <script>
                 .replace(" ", "\\u2028")   # JS line separators
                 .replace(" ", "\\u2029"))
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>100 Days of Loops</title>
<style>{PAGE_CSS}</style>
</head>
<body>
<h1>100 Days of Loops</h1>
<p class="intro">My fourth hundred-days project: a study of loops, mostly in
GraphViz and Python &mdash; ouroboroi, fractals, feedback systems, and
small terminal sketches. Click any figure to see it full size, with source.
<a href="https://github.com/{REPO}">Source on GitHub &uarr;</a></p>
<ul class="grid">
{os.linesep.join(cards)}
</ul>
<div id="modal"><a href="#" id="closeBtn" class="close">&times; close</a>
<div class="box" id="box"></div></div>
<script>{PAGE_JS.replace("__DATA__", data_json)}</script>
</body>
</html>
"""
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / "index.html").write_text(page, encoding="utf-8")


if __name__ == "__main__":
    build()
