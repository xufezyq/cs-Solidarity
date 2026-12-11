"""Local artwork and HTML-to-PNG rendering for Steam group reports."""
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from html import escape, unescape
from io import BytesIO
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import requests
from PIL import Image, UnidentifiedImageError


_CDNS = ("steamstatic.com", "steamcontent.com", "wmpvp.com", "csgo.com.cn",
         "5eplay.com", "5eplaycdn.com", "perfectworld.com", "steamcdn-a.akamaihd.net",
         "avatars.akamai.steamstatic.com", "avatars.fastly.steamstatic.com")


def asset_url(url):
    url = re.sub(r"^https?:\s*//", "https://", str(url or "").strip())
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or parsed.username or parsed.password or
                parsed.port not in (443, None) or
                not any(host == cdn or host.endswith("." + cdn) for cdn in _CDNS)):
            return ""
    except ValueError:
        return ""
    return url


def artwork(url, css_class="", fallback=""):
    candidates = [asset_url(url), asset_url(fallback)]
    sources = [escape(value, quote=True) for value in dict.fromkeys(candidates) if value]
    if not sources:
        return ""
    backup = f' data-backup="{sources[1]}"' if len(sources) > 1 else ""
    return f'<img class="{css_class}" alt="" data-art="{sources[0]}"{backup}>'


def avatar(name, url, fallback=""):
    return f'<span class="face">{escape(str(name or "?")[:1])}{artwork(url, fallback=fallback)}</span>'


def _read_art(url, cache):
    path = cache / (sha256(url.encode()).hexdigest() + ".jpg")
    try:
        if not path.is_file():
            with requests.get(url, stream=True, timeout=(2, 3), allow_redirects=False) as response:
                if response.status_code != 200:
                    return ""
                data = BytesIO()
                for chunk in response.iter_content(65536):
                    data.write(chunk)
                    if data.tell() > 5 * 1024 * 1024:
                        return ""
            data.seek(0)
            with Image.open(data) as img:
                if img.width * img.height > 16000000:
                    return ""
                img.thumbnail((960, 540))
                with NamedTemporaryFile(dir=cache, delete=False) as tmp:
                    temp = Path(tmp.name)
                try:
                    img.convert("RGB").save(temp, format="JPEG", quality=87)
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
        return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    except (requests.RequestException, OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return ""


def render_png(markup, path, selector, viewport_width):
    from playwright.sync_api import sync_playwright

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cache = path.parent.parent / "cs2_art"
    cache.mkdir(exist_ok=True)
    pattern = r' data-art="([^"]+)"(?: data-backup="([^"]+)")?'
    sources = re.findall(pattern, markup)
    urls = {url for url, _ in sources}
    with ThreadPoolExecutor(max_workers=6) as workers:
        def fetch(keys):
            return dict(zip(keys, workers.map(lambda u: _read_art(unescape(u), cache), keys)))
        assets = fetch(urls)
        backups = {backup for url, backup in sources if backup and not assets[url] and backup not in urls}
        assets.update(fetch(backups))

    def embed(match):
        uri = assets[match[1]] or assets.get(match[2], "")
        return f' src="{uri}"' if uri else ' style="display:none"'

    markup = re.sub(pattern, embed, markup)
    with sync_playwright() as engine:
        errors = []
        for channel in ("msedge", "chrome", None):
            try:
                browser = engine.chromium.launch(channel=channel, headless=True)
                break
            except Exception as exc:
                errors.append(str(exc))
        else:
            raise RuntimeError("浏览器启动失败 " + " | ".join(errors))
        try:
            page = browser.new_page(viewport={"width": viewport_width, "height": 1200},
                                    device_scale_factor=2, offline=True)
            page.set_content(markup, wait_until="load")
            page.locator(selector).screenshot(path=str(path), timeout=15000)
        finally:
            browser.close()
    return str(path)
