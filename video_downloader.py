"""
video_downloader.py — download de vídeo/áudio com yt-dlp.

Funciona para YouTube, X/Twitter, TikTok e Instagram (e muitos outros sites).
Nenhuma função aqui mexe na interface: o progresso é reportado por callbacks,
e o cancelamento é feito por um threading.Event.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable, Optional

import yt_dlp

from utils import (
    DownloadCancelled,
    DownloadResult,
    UserError,
    find_binary,
    format_eta,
    format_speed,
)

HEIGHTS = {"1080p": 1080, "720p": 720, "480p": 480}

ProgressCb = Callable[[float, str], None]


class _SilentLogger:
    """Impede o yt-dlp de escrever no console (que não existe no .exe sem janela)."""
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def build_format(quality: str, extra_filter: str = "") -> str:
    """Monta o seletor de formato do yt-dlp: melhor vídeo + melhor áudio, limitado pela altura."""
    height = HEIGHTS.get(quality)
    hf = f"[height<={height}]" if height else ""
    return f"bv*{hf}{extra_filter}+ba/b{hf}{extra_filter}"


def _js_runtimes() -> Optional[dict]:
    """
    O YouTube exige um runtime JavaScript externo (Deno é o padrão do yt-dlp).
    Usamos o Deno se existir (PATH ou ao lado do programa); senão tentamos o Node.
    """
    deno = find_binary("deno")
    if deno:
        return {"deno": {"path": deno}}
    if find_binary("node"):
        return {"deno": {}, "node": {}}
    return None


def download_video(
    url: str,
    dest_dir: str,
    quality: str = "Melhor disponível",
    audio_only: bool = False,
    playlist: bool = False,
    platform: str = "",
    cookies_browser: str = "Nenhum",
    cookies_file: str = "",
    on_progress: Optional[ProgressCb] = None,
    on_status: Optional[Callable[[str], None]] = None,
    on_title: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> DownloadResult:
    on_progress = on_progress or (lambda frac, text: None)
    on_status = on_status or (lambda text: None)
    on_title = on_title or (lambda text: None)
    cancel_event = cancel_event or threading.Event()

    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)

    # --- FFmpeg: necessário para juntar vídeo+áudio e para converter em MP3 ----
    ffmpeg = find_binary("ffmpeg")
    ffmpeg_dir = str(Path(ffmpeg).parent) if ffmpeg else None
    if audio_only and not ffmpeg:
        raise UserError(
            "Para baixar só o áudio em MP3 é preciso instalar o FFmpeg (veja o README) "
            "e reiniciar o programa."
        )

    # --- Formato ------------------------------------------------------------
    height = HEIGHTS.get(quality)
    hf = f"[height<={height}]" if height else ""
    if audio_only:
        fmt = "bestaudio/best"
    elif not ffmpeg:
        # Sem FFmpeg não dá para juntar streams separados: pega um arquivo único (até ~720p no YouTube).
        on_status("FFmpeg não encontrado: baixando em arquivo único (qualidade pode ser menor)…")
        fmt = f"b{hf}[ext=mp4]/b{hf}/b"
    elif platform == "tiktok":
        # TikTok: o formato "download" é o que tem marca d'água. Preferimos qualquer outro formato
        # e só caímos nele se for o único disponível.
        fmt = build_format(quality, "[format_id!*=download]") + "/" + build_format(quality) + "/b"
    else:
        fmt = build_format(quality) + "/b"

    # --- Nome do arquivo ------------------------------------------------------
    if playlist:
        # Pasta com o nome da playlist + número do vídeo (se o link não for playlist, vira só o título).
        name_tpl = "%(playlist_title&{}/|)s%(playlist_index&{} - |)s%(title).120s [%(id)s].%(ext)s"
    else:
        name_tpl = "%(title).120s [%(id)s].%(ext)s"

    # --- Estado compartilhado entre os hooks ----------------------------------
    files: list[str] = []
    finished_parts: dict[str, int] = {}
    titles_sent: set[str] = set()

    def progress_hook(d: dict) -> None:
        if cancel_event.is_set():
            raise DownloadCancelled()
        info = d.get("info_dict") or {}
        vid = str(info.get("id") or "")
        title = info.get("title")
        if title and vid not in titles_sent:
            titles_sent.add(vid)
            on_title(str(title))

        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            frac_file = (d.get("downloaded_bytes") or 0) / total if total else 0.0
            # vídeo+áudio separados = 2 arquivos; deixa a barra andar 0→100% uma vez só
            parts = len(info.get("requested_formats") or []) or 1
            frac_item = (finished_parts.get(vid, 0) + frac_file) / parts
            # playlist: posição do item atual dentro do total
            idx = info.get("playlist_index") or 1
            count = info.get("n_entries") or 1
            overall = min(((idx - 1) + min(frac_item, 1.0)) / count, 0.99)
            bits = [f"{overall * 100:.0f}%"]
            if count > 1:
                bits.append(f"item {idx}/{count}")
            speed = format_speed(d.get("speed"))
            if speed:
                bits.append(speed)
            eta = format_eta(d.get("eta"))
            if eta:
                bits.append(f"faltam {eta}")
            on_progress(overall, " • ".join(bits))
        elif d.get("status") == "finished":
            finished_parts[vid] = finished_parts.get(vid, 0) + 1

    def postprocessor_hook(d: dict) -> None:
        if cancel_event.is_set():
            raise DownloadCancelled()
        if d.get("status") == "started":
            on_status("Processando com FFmpeg (juntando/convertendo)…")

    ydl_opts: dict = {
        "format": fmt,
        "outtmpl": str(dest / name_tpl),
        "noplaylist": not playlist,
        "windowsfilenames": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 20,
        "concurrent_fragment_downloads": 4,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentLogger(),
        "progress_hooks": [progress_hook],
        "postprocessor_hooks": [postprocessor_hook],
        "post_hooks": [lambda path: files.append(str(path))],
    }
    if playlist:
        ydl_opts["ignoreerrors"] = "only_download"  # um vídeo indisponível não derruba a playlist
    if ffmpeg_dir:
        ydl_opts["ffmpeg_location"] = ffmpeg_dir
    if not audio_only:
        ydl_opts["merge_output_format"] = "mp4"
        # Prefere maior resolução e, dentro dela, MP4/M4A (mais compatível com editores de vídeo).
        ydl_opts["format_sort"] = ["res", "ext:mp4:m4a"]
    else:
        ydl_opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
        ]
    runtimes = _js_runtimes()
    if runtimes:
        ydl_opts["js_runtimes"] = runtimes

    # --- Cookies (Instagram/X/YouTube com login) -------------------------------
    if cookies_file and os.path.isfile(cookies_file):
        ydl_opts["cookiefile"] = cookies_file
    elif cookies_browser and cookies_browser != "Nenhum":
        ydl_opts["cookiesfrombrowser"] = (cookies_browser.lower(),)

    on_status("Obtendo informações do link…")
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)

    if cancel_event.is_set():
        raise DownloadCancelled()
    if not info:
        raise UserError("Não foi possível baixar este link (conteúdo indisponível ou privado).")

    # Fallback: caso os post_hooks não tenham registrado nada, lê do resultado do yt-dlp.
    if not files:
        entries = info.get("entries") or [info]
        for entry in entries:
            for item in (entry or {}).get("requested_downloads") or []:
                if item.get("filepath"):
                    files.append(item["filepath"])

    title = str(info.get("title") or url)
    if info.get("_type") == "playlist" or len(files) > 1:
        summary = f"{len(files)} arquivo(s) baixado(s)"
    else:
        summary = "Download concluído"
    return DownloadResult(
        title=title,
        files=files,
        folder=str(Path(files[0]).parent) if files else str(dest),
        summary=summary,
    )
