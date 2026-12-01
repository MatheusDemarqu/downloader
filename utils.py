"""
utils.py — funções de apoio usadas por todos os módulos.

Contém:
  - exceções próprias (cancelamento e erros "amigáveis");
  - detecção de plataforma a partir do link;
  - tradução de erros técnicos para mensagens claras em português;
  - localização de binários externos (FFmpeg, Deno) e utilitários de arquivo.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import requests

# --------------------------------------------------------------------------- #
# Constantes
# --------------------------------------------------------------------------- #
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif", ".tif", ".tiff")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

PLATFORM_NAMES = {
    "youtube": "YouTube",
    "twitter": "X / Twitter",
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "image": "Imagem direta",
    "web": "Página web",
}


# --------------------------------------------------------------------------- #
# Exceções e resultado
# --------------------------------------------------------------------------- #
class DownloadCancelled(Exception):
    """Lançada quando o usuário cancela um download."""


class UserError(Exception):
    """Erro cuja mensagem já está pronta para ser mostrada ao usuário."""


@dataclass
class DownloadResult:
    """O que um downloader devolve ao terminar."""
    title: str = ""
    files: list = field(default_factory=list)
    folder: str = ""
    summary: str = ""


# --------------------------------------------------------------------------- #
# Links e plataformas
# --------------------------------------------------------------------------- #
def extract_urls(text: str) -> list[str]:
    """Extrai todos os links http(s) de um texto (sem repetir, na ordem)."""
    urls: list[str] = []
    for raw in URL_RE.findall(text or ""):
        url = raw.rstrip(".,;:!?)]}")
        if url not in urls:
            urls.append(url)
    return urls


def detect_platform(url: str) -> str:
    """Retorna: youtube | twitter | tiktok | instagram | image | web."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    def match(*domains: str) -> bool:
        return any(host == d or host.endswith("." + d) for d in domains)

    if match("youtube.com", "youtu.be", "youtube-nocookie.com"):
        return "youtube"
    if match("twitter.com", "x.com"):
        return "twitter"
    if match("tiktok.com"):
        return "tiktok"
    if match("instagram.com", "instagr.am"):
        return "instagram"
    if parsed.path.lower().endswith(IMAGE_EXTS) or host == "pbs.twimg.com":
        return "image"
    return "web"


# --------------------------------------------------------------------------- #
# Tradução de erros
# --------------------------------------------------------------------------- #
_MSG_NET = "Sem conexão com a internet (ou o site não respondeu). Verifique sua rede e tente de novo."
_MSG_LOGIN = (
    "Este conteúdo exige login. Em \"Login\", escolha o navegador onde você está "
    "conectado (Firefox é o mais confiável) ou selecione um arquivo cookies.txt."
)

# (palavras-chave em minúsculas, mensagem). A ORDEM IMPORTA: a primeira que casar vence.
_RULES: list[tuple[tuple[str, ...], str]] = [
    (("private video", "is private", "protected account", "protected tweet", "profile is private"),
     "Este conteúdo é privado. Só é possível baixar se você tiver acesso e informar seus cookies em \"Login\"."),
    (("not a bot", "confirm you’re not", "confirm you're not"),
     "O YouTube pediu verificação anti-robô. Escolha seu navegador em \"Login\" (cookies) e tente novamente."),
    (("age-restricted", "confirm your age", "age restricted", "inappropriate for some users"),
     "Vídeo com restrição de idade. É preciso estar logado: use a opção \"Login\" (cookies do navegador)."),
    (("members-only", "members only", "join this channel"),
     "Vídeo exclusivo para membros do canal."),
    (("requested format is not available", "requested format not available"),
     "A qualidade escolhida não está disponível para este vídeo. Tente \"Melhor disponível\"."),
    (("geo-restrict", "geo restrict", "in your country"),
     "Este conteúdo está bloqueado na sua região."),
    (("copyright",),
     "Este conteúdo foi bloqueado por direitos autorais."),
    (("login required", "log in", "logged in", "sign in", "authrequired", "authenticationerror",
      "authentication", "requires login", "cookies", "empty media response", "nsfw"),
     _MSG_LOGIN),
    (("unsupported url", "no suitable extractor"),
     "Link não suportado para vídeo. Se for uma imagem ou página, troque o modo para \"Imagens\"."),
    (("no video could be found", "no video formats", "does not contain any video", "there is no video"),
     "Não há vídeo neste link. Se o post só tem fotos, troque o modo para \"Imagens\"."),
    (("http error 429", "too many requests", "rate limit", "rate-limit"),
     "O site limitou as requisições (muitos acessos). Aguarde alguns minutos e tente de novo."),
    (("http error 403", "forbidden"),
     "O site negou o acesso (403). Tente usar \"Login\" (cookies) ou aguarde um pouco."),
    (("video unavailable", "unavailable", "has been removed", "been deleted", "no longer available",
      "does not exist", "not available", "account has been terminated", "notfounderror",
      "http error 404", "404"),
     "Conteúdo indisponível: foi removido, o link está errado ou não existe mais."),
    (("invalid url", "is not a valid url", "invalid argument"),
     "Link inválido. Confira se copiou o endereço completo."),
    (("ffmpeg", "ffprobe", "postprocessing"),
     "O FFmpeg não foi encontrado ou falhou. Instale-o e coloque-o no PATH (veja o README)."),
    (("getaddrinfo failed", "urlopen error", "connection", "timed out", "timeout",
      "network is unreachable", "name or service not known", "temporary failure in name resolution",
      "unable to download", "remote end closed", "ssl"),
     _MSG_NET),
]


def friendly_error(exc: BaseException) -> str:
    """Converte qualquer exceção em uma mensagem clara em português."""
    if isinstance(exc, UserError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "Sem permissão para gravar nessa pasta. Escolha outra pasta de destino."
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return "Sem espaço em disco na pasta de destino."
    if isinstance(exc, requests.exceptions.ConnectionError):
        return _MSG_NET
    if isinstance(exc, requests.exceptions.Timeout):
        return "O site demorou demais para responder. Tente novamente."
    if isinstance(exc, (requests.exceptions.MissingSchema, requests.exceptions.InvalidURL,
                        requests.exceptions.InvalidSchema)):
        return "Link inválido. Confira se copiou o endereço completo (começando com http)."
    if isinstance(exc, requests.exceptions.HTTPError):
        code = exc.response.status_code if exc.response is not None else None
        if code in (401, 403):
            return "O site negou o acesso (pode exigir login)."
        if code == 404:
            return "Página ou imagem não encontrada (erro 404)."
        if code == 429:
            return "O site limitou as requisições. Aguarde alguns minutos."

    raw = ANSI_RE.sub("", str(exc)).strip()
    low = raw.lower()
    for keywords, message in _RULES:
        if any(k in low for k in keywords):
            return message
    first_line = raw.splitlines()[0] if raw else exc.__class__.__name__
    return f"Não foi possível concluir o download: {first_line[:200]}"


# --------------------------------------------------------------------------- #
# Binários externos (FFmpeg, Deno...)
# --------------------------------------------------------------------------- #
def app_dir() -> Path:
    """Pasta do programa (ao lado do .exe quando empacotado)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def _search_dirs() -> list[Path]:
    dirs = [app_dir()]
    meipass = getattr(sys, "_MEIPASS", None)  # pasta temporária do PyInstaller --onefile
    if meipass:
        dirs.append(Path(meipass))
    return dirs


def find_binary(name: str) -> str | None:
    """Procura um executável no PATH e, depois, ao lado do programa."""
    found = shutil.which(name)
    if found:
        return found
    exe = name + (".exe" if os.name == "nt" else "")
    for base in _search_dirs():
        for sub in ("", "ffmpeg", "ffmpeg/bin", "bin"):
            candidate = base / sub / exe
            if candidate.is_file():
                return str(candidate)
    return None


# --------------------------------------------------------------------------- #
# Arquivos e formatação
# --------------------------------------------------------------------------- #
def sanitize_filename(name: str, max_len: int = 150) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return (name or "arquivo")[:max_len]


def unique_path(path: Path) -> Path:
    """Se o arquivo já existir, acrescenta (1), (2)... ao nome."""
    if not path.exists():
        return path
    n = 1
    while True:
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def format_speed(bytes_per_sec: float | None) -> str:
    if not bytes_per_sec:
        return ""
    value = float(bytes_per_sec)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1024 or unit == "GB/s":
            return f"{value:.1f} {unit}"
        value /= 1024
    return ""


def format_eta(seconds: float | None) -> str:
    if seconds is None:
        return ""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def shorten(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def open_in_explorer(path: str) -> None:
    """Abre a pasta (e seleciona o arquivo, se for um arquivo) no Explorer."""
    if not path:
        return
    p = Path(path)
    try:
        if os.name == "nt":
            if p.is_file():
                subprocess.Popen(["explorer", "/select,", str(p)])
            else:
                os.startfile(str(p if p.is_dir() else p.parent))  # type: ignore[attr-defined]
        else:  # Linux/macOS (só para testes)
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.Popen([opener, str(p if p.is_dir() else p.parent)])
    except OSError:
        pass
