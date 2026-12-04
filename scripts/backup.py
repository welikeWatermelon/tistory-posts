"""
티스토리 공개 글을 마크다운으로 백업하는 스크립트.

- 최신 글: RSS(최대 50개)
- 전체 글: sitemap.xml (FULL_SCAN=true 이거나 첫 실행일 때)
- 글 번호(id)를 기준으로 같은 글을 판단하고, 제목이 바뀌면 파일 이름만 바꾼다.
- 공개 → 비공개로 바뀐 글은 지우지 않고 그대로 둔다.
"""

import hashlib
import json
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from markdownify import markdownify as to_markdown

BLOG_URL = os.environ.get("BLOG_URL", "https://bill5500.tistory.com").rstrip("/")
FULL_SCAN = os.environ.get("FULL_SCAN", "false").strip().lower() == "true"

ROOT = Path(__file__).resolve().parent.parent
POSTS_DIR = ROOT / "posts"
IMAGES_DIR = ROOT / "images"
INDEX_FILE = ROOT / "index.json"

BLOG_HOST = urlparse(BLOG_URL).netloc
POST_PATH = re.compile(r"^/(\d+|entry/.+)/?$")
BODY_SELECTORS = [
    "div.tt_article_useless_p_margin",
    "div.contents_style",
    "div.entry-content",
    "div.article_view",
    "article",
]
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}

session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; tistory-backup/1.0)"})


# ---------- HTTP ----------

def get(url: str):
    for attempt in range(3):
        try:
            res = session.get(url, timeout=20)
            if res.status_code == 200:
                return res
            if res.status_code in (403, 404):
                return None
        except requests.RequestException:
            pass
        time.sleep(2 * (attempt + 1))
    return None


# ---------- 글 주소 모으기 ----------

def is_post_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.netloc == BLOG_HOST and POST_PATH.match(parsed.path) is not None


def rss_urls() -> list[str]:
    res = get(f"{BLOG_URL}/rss")
    if res is None:
        print("[warn] RSS를 읽지 못했습니다. RSS 공개 설정을 확인하세요.")
        return []
    root = ET.fromstring(res.content)
    return [link.text.strip() for link in root.iter("link")
            if link.text and is_post_url(link.text.strip())]


def sitemap_urls(url: str | None = None) -> list[str]:
    res = get(url or f"{BLOG_URL}/sitemap.xml")
    if res is None:
        print("[warn] sitemap.xml을 읽지 못했습니다.")
        return []
    root = ET.fromstring(res.content)
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    if root.tag.endswith("sitemapindex"):
        urls = []
        for loc in root.findall("sm:sitemap/sm:loc", ns):
            urls += sitemap_urls(loc.text.strip())
        return urls
    return [loc.text.strip() for loc in root.findall("sm:url/sm:loc", ns)
            if loc.text and is_post_url(loc.text.strip())]


# ---------- 글 한 편 가져오기 ----------

def meta(soup: BeautifulSoup, prop: str) -> str | None:
    tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
    return tag.get("content") if tag and tag.get("content") else None


def extract_post_id(soup: BeautifulSoup, url: str) -> int | None:
    plink = meta(soup, "dg:plink")
    if plink:
        m = re.search(r"/(\d+)/?$", plink)
        if m:
            return int(m.group(1))
    txid = meta(soup, "article:txid")
    if txid and "_" in txid:
        tail = txid.rsplit("_", 1)[-1]
        if tail.isdigit():
            return int(tail)
    m = re.match(r"^/(\d+)/?$", urlparse(url).path)
    return int(m.group(1)) if m else None


def fetch_post(url: str) -> dict | None:
    res = get(url)
    if res is None:
        return None
    soup = BeautifulSoup(res.text, "html.parser")

    post_id = extract_post_id(soup, url)
    if post_id is None:
        print(f"[skip] 글 번호를 찾지 못함: {url}")
        return None

    body = next((soup.select_one(s) for s in BODY_SELECTORS if soup.select_one(s)), None)
    if body is None:
        print(f"[skip] 본문 영역을 찾지 못함: {url}")
        return None

    return {
        "id": post_id,
        "url": f"{BLOG_URL}/{post_id}",
        "title": (meta(soup, "og:title") or soup.title.string or f"post-{post_id}").strip(),
        "published": meta(soup, "article:published_time") or "",
        "body": body,
    }


# ---------- 이미지 / 마크다운 ----------

def save_images(body, post_id: int) -> None:
    for img in body.find_all("img"):
        src = img.get("src") or img.get("data-src")
        if not src:
            continue
        if src.startswith("//"):
            src = "https:" + src
        if not src.startswith("http"):
            continue

        ext = os.path.splitext(urlparse(src).path)[1].lower()
        if ext not in IMAGE_EXTS:
            ext = ".png"
        name = hashlib.sha1(src.encode()).hexdigest()[:12] + ext
        dest = IMAGES_DIR / str(post_id) / name

        if not dest.exists():
            res = get(src)
            if res is None:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(res.content)

        img["src"] = f"../images/{post_id}/{name}"
        for attr in ("srcset", "data-src", "data-origin-src", "data-url", "onerror"):
            img.attrs.pop(attr, None)


def render(post: dict) -> str:
    content = to_markdown(str(post["body"]), heading_style="ATX", bullets="-")
    content = re.sub(r"\n{3,}", "\n\n", content).strip()
    title = post["title"].replace('"', '\\"')
    return (
        "---\n"
        f"id: {post['id']}\n"
        f'title: "{title}"\n'
        f"url: {post['url']}\n"
        f"published: {post['published']}\n"
        "---\n\n"
        f"{content}\n"
    )


def slugify(title: str) -> str:
    slug = re.sub(r'[\\/:*?"<>|#%&{}$!\'@`=+^\[\]]', "", title)
    slug = re.sub(r"\s+", "-", slug.strip())
    return slug[:60].strip("-.") or "untitled"


# ---------- Git ----------

def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, check=False, capture_output=True, text=True)


def commit(message: str) -> None:
    git("add", "-A")
    if git("diff", "--cached", "--quiet").returncode != 0:
        git("commit", "-m", message)
        print(f"[commit] {message}")


# ---------- main ----------

def load_index() -> dict:
    if INDEX_FILE.exists():
        return json.loads(INDEX_FILE.read_text(encoding="utf-8"))
    return {}


def save_index(index: dict) -> None:
    ordered = dict(sorted(index.items(), key=lambda kv: int(kv[0])))
    INDEX_FILE.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    POSTS_DIR.mkdir(exist_ok=True)
    index = load_index()

    urls = rss_urls()
    if FULL_SCAN or not index:
        print("[info] 전체 글 점검(sitemap)을 함께 실행합니다.")
        urls += sitemap_urls()
    urls = list(dict.fromkeys(urls))
    print(f"[info] 확인할 글 주소 {len(urls)}개")

    seen: set[int] = set()
    for url in urls:
        post = fetch_post(url)
        if post is None or post["id"] in seen:
            continue
        seen.add(post["id"])

        pid = post["id"]
        key = str(pid)
        rel_path = f"posts/{pid:04d}-{slugify(post['title'])}.md"

        save_images(post["body"], pid)
        text = render(post)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()

        prev = index.get(key)
        if prev and prev["hash"] == digest and prev["file"] == rel_path:
            continue

        if prev is None:
            action = "add"
        elif prev["file"] != rel_path:
            action = "rename"
            old = ROOT / prev["file"]
            if old.exists():
                old.rename(ROOT / rel_path)
        else:
            action = "update"

        (ROOT / rel_path).write_text(text, encoding="utf-8")
        index[key] = {"file": rel_path, "title": post["title"], "hash": digest}
        save_index(index)
        commit(f"{action}: #{pid} {post['title']}")
        time.sleep(0.5)

    print(f"[done] 확인한 글 {len(seen)}개")


if __name__ == "__main__":
    main()
