"""
image_downloader.py — download de imagens.

Três caminhos, escolhidos automaticamente por fetch_images():
  1. Link direto de imagem (.jpg, .png... ou pbs.twimg.com) -> baixa o arquivo.
  2. Página web qualquer -> requests + BeautifulSoup lista as imagens da página.
  3. Posts do Instagram e do X/Twitter -> gallery-dl lista as imagens do post.

Em todos os casos o resultado é uma lista de ImageItem; a interface mostra a
seleção (miniaturas + checkboxes) e depois chama download_images().
"""
from __future__ import annotations

import logging
import mimetypes
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from utils import (
    IMAGE_EXTS,
    DownloadCancelled,
    DownloadResult,
    UserError,
    sanitize_filename,
    unique_path,
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}
SOCIAL_IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif"}
CTYPE_TO_EXT = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/gif": ".gif", "image/avif": ".avif", "image/bmp": ".bmp", "image/tiff": ".tif",
}

ProgressCb = Callable[[float, str], None]


@dataclass
class ImageItem:
    url: str
    name: str = ""
    referer: str = ""


def origin_of(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}/" if p.netloc else ""


def _name_from_url(url: str, index: int = 1) -> str:
    p = urlparse(url)
    base = unquote(os.path.basename(p.path)) or f"imagem_{index}"
    if "." not in base:  # ex.: pbs.twimg.com/media/XXXX?format=jpg&name=orig
        fmt = parse_qs(p.query).get("format", [None])[0]
        if fmt:
            base += "." + fmt
    return sanitize_filename(base)


# --------------------------------------------------------------------------- #
# 2) Páginas web: requests + BeautifulSoup
# --------------------------------------------------------------------------- #
def _best_from_srcset(srcset: Optional[str]) -> Optional[str]:
    """Escolhe a maior imagem de um atributo srcset ("a.jpg 480w, b.jpg 1080w")."""
    if not srcset:
        return None
    best_url, best_weight = None, -1.0
    for part in srcset.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        weight = 1.0
        if len(tokens) > 1:
            try:
                weight = float(tokens[1][:-1])
            except ValueError:
                pass
        if weight > best_weight:
            best_url, best_weight = tokens[0], weight
    return best_url


def scan_page(url: str) -> list[ImageItem]:
    """Lista as imagens de uma página (og:image, <img>, <picture>, links para imagens)."""
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()

    # O link já era uma imagem (sem extensão na URL)
    if r.headers.get("Content-Type", "").lower().startswith("image/"):
        return [ImageItem(r.url, _name_from_url(r.url), origin_of(r.url))]

    soup = BeautifulSoup(r.text, "html.parser")
    found: list[str] = []

    def add(raw: Optional[str]) -> None:
        if not raw:
            return
        raw = raw.strip()
        if raw.startswith(("data:", "javascript:", "#")):
            return
        full = urljoin(r.url, raw)
        parsed = urlparse(full)
        if parsed.scheme not in ("http", "https"):
            return
        if parsed.path.lower().endswith((".svg", ".ico")):
            return
        found.append(full)

    for tag in soup.find_all("meta"):
        key = (tag.get("property") or tag.get("name") or "").lower()
        if key in ("og:image", "og:image:url", "twitter:image", "twitter:image:src"):
            add(tag.get("content"))

    for img in soup.find_all("img"):
        best = _best_from_srcset(img.get("srcset") or img.get("data-srcset"))
        if not best:
            for attr in ("data-src", "data-original", "data-lazy-src", "data-full-url", "src"):
                if img.get(attr):
                    best = img.get(attr)
                    break
        add(best)

    for source in soup.find_all("source"):
        add(_best_from_srcset(source.get("srcset") or source.get("data-srcset")))

    for a in soup.find_all("a", href=True):
        if urlparse(a["href"]).path.lower().endswith(IMAGE_EXTS):
            add(a["href"])

    items, seen = [], set()
    for i, link in enumerate(found, start=1):
        if link not in seen:
            seen.add(link)
            items.append(ImageItem(link, _name_from_url(link, i), r.url))
    return items


# --------------------------------------------------------------------------- #
# 3) Instagram / X: gallery-dl
# --------------------------------------------------------------------------- #
class _LogCapture(logging.Handler):
    """Guarda as mensagens de aviso/erro do gallery-dl (ele não lança exceções, só registra)."""
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.messages.append(record.getMessage())
        except Exception:
            pass


def _setup_gallery_dl(dest_dir: str, cookies_browser: str, cookies_file: str) -> None:
    from gallery_dl import config

    config.clear()
    config.set(("extractor",), "base-directory", str(dest_dir))
    # só imagens (ignora vídeos do mesmo post)
    config.set(("extractor",), "image-filter", "extension in ('jpg','jpeg','png','webp','gif')")
    if cookies_file and os.path.isfile(cookies_file):
        config.set(("extractor",), "cookies", cookies_file)
    elif cookies_browser and cookies_browser != "Nenhum":
        config.set(("extractor",), "cookies", [cookies_browser.lower()])


def list_social_images(url: str, cookies_browser: str = "Nenhum", cookies_file: str = "") -> list[ImageItem]:
    """Usa o gallery-dl (DataJob) para listar as imagens de um post, sem baixar nada."""
    from gallery_dl import job

    try:
        from gallery_dl.extractor.message import Message
        url_msg = Message.Url
    except Exception:  # versões diferentes: o código numérico de "Url" é 3
        url_msg = 3

    _setup_gallery_dl(str(Path.home()), cookies_browser, cookies_file)
    capture = _LogCapture()
    root = logging.getLogger()
    root.addHandler(capture)
    try:
        data_job = job.DataJob(url, file=None)  # file=None: só coleta, não imprime
        status = data_job.run()
    finally:
        root.removeHandler(capture)

    items: list[ImageItem] = []
    for entry in data_job.data:
        if len(entry) < 3 or entry[0] != url_msg:
            continue
        file_url, meta = entry[1], (entry[2] or {})
        if not isinstance(file_url, str) or not file_url.startswith("http"):
            continue
        ext = str(meta.get("extension") or "").lower()
        if ext and ext not in SOCIAL_IMAGE_EXTS:
            continue
        category = str(meta.get("category") or "")
        stem = str(meta.get("filename") or len(items) + 1)
        name = sanitize_filename(f"{category}_{stem}.{ext or 'jpg'}" if category else f"{stem}.{ext or 'jpg'}")
        items.append(ImageItem(file_url, name, origin_of(url)))

    if not items:
        if status and capture.messages:
            raise RuntimeError(capture.messages[-1])  # friendly_error() traduz
        raise UserError(
            "Nenhuma imagem encontrada neste post. Ele pode ter só vídeo (use o modo Vídeo) "
            "ou exigir login (use a opção \"Login\")."
        )
    return items


def download_social_direct(
    url: str, dest_dir: str, cookies_browser: str = "Nenhum", cookies_file: str = ""
) -> DownloadResult:
    """Plano B: se a listagem falhar por incompatibilidade de versão, o gallery-dl baixa tudo sozinho."""
    from gallery_dl import config, job

    Path(dest_dir).mkdir(parents=True, exist_ok=True)
    _setup_gallery_dl(dest_dir, cookies_browser, cookies_file)
    config.set(("extractor",), "directory", [])  # sem subpastas
    capture = _LogCapture()
    root = logging.getLogger()
    root.addHandler(capture)
    try:
        status = job.DownloadJob(url).run()
    finally:
        root.removeHandler(capture)
    if status and capture.messages:
        raise RuntimeError(capture.messages[-1])
    return DownloadResult(title=url, folder=str(dest_dir), summary="Download concluído (gallery-dl)")


# --------------------------------------------------------------------------- #
# Descoberta (escolhe o caminho certo) e download
# --------------------------------------------------------------------------- #
def fetch_images(url: str, platform: str, cookies_browser: str = "Nenhum", cookies_file: str = "") -> list[ImageItem]:
    if platform in ("instagram", "twitter"):
        return list_social_images(url, cookies_browser, cookies_file)
    if platform == "image":
        return [ImageItem(url, _name_from_url(url), origin_of(url))]
    return scan_page(url)


def _download_one(
    session: requests.Session,
    item: ImageItem,
    dest: Path,
    on_frac: Callable[[float], None],
    cancel_event: threading.Event,
) -> Path:
    referer = item.referer or origin_of(item.url)
    with session.get(item.url, headers={"Referer": referer} if referer else {}, stream=True, timeout=30) as r:
        r.raise_for_status()
        ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype and not ctype.startswith("image/") and ctype != "application/octet-stream":
            raise UserError("O link não aponta para uma imagem.")

        name = item.name or _name_from_url(item.url)
        root, ext = os.path.splitext(name)
        if ext.lower() not in IMAGE_EXTS:
            ext = CTYPE_TO_EXT.get(ctype) or mimetypes.guess_extension(ctype or "") or ".jpg"
            name = root + ext
        path = unique_path(dest / sanitize_filename(name))

        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        try:
            with open(path, "wb") as f:
                for chunk in r.iter_content(65536):
                    if cancel_event.is_set():
                        raise DownloadCancelled()
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        on_frac(min(done / total, 1.0))
        except BaseException:
            path.unlink(missing_ok=True)  # não deixa arquivo pela metade
            raise
    on_frac(1.0)
    return path


def download_images(
    items: list[ImageItem],
    dest_dir: str,
    on_progress: Optional[ProgressCb] = None,
    on_status: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    folder_name: Optional[str] = None,
) -> DownloadResult:
    on_progress = on_progress or (lambda frac, text: None)
    on_status = on_status or (lambda text: None)
    cancel_event = cancel_event or threading.Event()

    dest = Path(dest_dir)
    if len(items) > 1:  # várias imagens: cria uma subpasta para não bagunçar
        dest = dest / sanitize_filename(folder_name or f"imagens_{time.strftime('%Y%m%d_%H%M%S')}")
    dest.mkdir(parents=True, exist_ok=True)

    session = requests.Session()
    session.headers.update(HEADERS)
    n = len(items)
    files: list[str] = []
    last_error: Optional[BaseException] = None

    for i, item in enumerate(items):
        if cancel_event.is_set():
            raise DownloadCancelled()
        on_status(f"Baixando imagem {i + 1} de {n}…")
        try:
            path = _download_one(
                session, item, dest,
                lambda frac, i=i: on_progress(min((i + frac) / n, 0.99), f"{i + 1}/{n} • {((i + frac) / n) * 100:.0f}%"),
                cancel_event,
            )
            files.append(str(path))
        except DownloadCancelled:
            raise
        except Exception as exc:  # uma imagem com erro não derruba as outras
            last_error = exc

    if not files:
        raise last_error or UserError("Nenhuma imagem foi baixada.")

    summary = f"{len(files)} de {n} imagem(ns) baixada(s)"
    if len(files) < n:
        summary += f" ({n - len(files)} falharam)"
    return DownloadResult(
        title=items[0].name if n == 1 else f"{n} imagens",
        files=files,
        folder=str(dest),
        summary=summary,
    )
