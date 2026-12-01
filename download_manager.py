"""
download_manager.py — fila de downloads com várias threads de trabalho.

A interface NUNCA é tocada daqui (Tkinter não é thread-safe). Cada vez que um
job muda, ele é colocado em `manager.events`; a interface lê essa fila a cada
~100 ms e atualiza a tela.
"""
from __future__ import annotations

import itertools
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import urlparse

import image_downloader
import video_downloader
from utils import DownloadCancelled, DownloadResult, UserError, friendly_error

_ids = itertools.count(1)

STATUS_QUEUED = "Na fila"
STATUS_RUNNING = "Baixando"
STATUS_DONE = "Concluído"
STATUS_ERROR = "Erro"
STATUS_CANCELLED = "Cancelado"
FINAL_STATES = (STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED)


@dataclass
class Job:
    url: str
    mode: str                                  # "video" | "image"
    platform: str = ""
    options: dict = field(default_factory=dict)
    id: int = field(default_factory=lambda: next(_ids))
    status: str = STATUS_QUEUED
    progress: float = 0.0
    message: str = ""
    title: str = ""
    path: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event)

    @property
    def finished(self) -> bool:
        return self.status in FINAL_STATES


# Tipo da função que a interface fornece para o usuário escolher imagens.
# Recebe (itens, link, cancel_event) e devolve a lista escolhida (ou None se cancelou).
Selector = Callable[[list, str, threading.Event], Optional[list]]


class DownloadManager:
    def __init__(self, selector: Selector, workers: int = 2) -> None:
        self.events: "queue.Queue[Job]" = queue.Queue()
        self._queue: "queue.Queue[Job]" = queue.Queue()
        self._selector = selector
        self._jobs: list[Job] = []
        for _ in range(max(1, workers)):
            threading.Thread(target=self._worker, daemon=True).start()

    # ---- API usada pela interface ------------------------------------------ #
    def submit(self, job: Job) -> None:
        self._jobs.append(job)
        self._queue.put(job)
        self._notify(job)

    def cancel(self, job: Job) -> None:
        job.cancel_event.set()
        if job.status == STATUS_QUEUED:  # ainda não começou: cancela na hora
            self._finish(job, STATUS_CANCELLED, "Cancelado antes de iniciar.")

    def shutdown(self) -> None:
        for job in self._jobs:
            if not job.finished:
                job.cancel_event.set()

    # ---- internos ----------------------------------------------------------- #
    def _notify(self, job: Job) -> None:
        self.events.put(job)

    def _finish(self, job: Job, status: str, message: str = "") -> None:
        job.status = status
        job.message = message
        if status == STATUS_DONE:
            job.progress = 1.0
        self._notify(job)

    def _worker(self) -> None:
        while True:
            job = self._queue.get()
            if job.finished:  # foi cancelado enquanto esperava na fila
                continue
            job.status = STATUS_RUNNING
            job.message = "Iniciando…"
            self._notify(job)
            try:
                result = self._run_image(job) if job.mode == "image" else self._run_video(job)
                job.title = result.title or job.title
                job.path = result.files[0] if len(result.files) == 1 else (result.folder or "")
                self._finish(job, STATUS_DONE, result.summary)
            except DownloadCancelled:
                self._finish(job, STATUS_CANCELLED, "Cancelado pelo usuário.")
            except Exception as exc:  # noqa: BLE001 — qualquer erro vira mensagem amigável
                if job.cancel_event.is_set():  # o yt-dlp às vezes embrulha o cancelamento em outro erro
                    self._finish(job, STATUS_CANCELLED, "Cancelado pelo usuário.")
                else:
                    self._finish(job, STATUS_ERROR, friendly_error(exc))

    # callbacks que atualizam o job e avisam a interface
    def _progress(self, job: Job, frac: float, text: str) -> None:
        job.progress, job.message = frac, text
        self._notify(job)

    def _status(self, job: Job, text: str) -> None:
        job.message = text
        self._notify(job)

    def _title(self, job: Job, text: str) -> None:
        job.title = text
        self._notify(job)

    # ---- tipos de job -------------------------------------------------------- #
    def _run_video(self, job: Job) -> DownloadResult:
        o = job.options
        return video_downloader.download_video(
            job.url,
            o["dest_dir"],
            quality=o.get("quality", "Melhor disponível"),
            audio_only=o.get("audio_only", False),
            playlist=o.get("playlist", False),
            platform=job.platform,
            cookies_browser=o.get("cookies_browser", "Nenhum"),
            cookies_file=o.get("cookies_file", ""),
            on_progress=lambda f, t: self._progress(job, f, t),
            on_status=lambda t: self._status(job, t),
            on_title=lambda t: self._title(job, t),
            cancel_event=job.cancel_event,
        )

    def _run_image(self, job: Job) -> DownloadResult:
        o = job.options
        cookies = (o.get("cookies_browser", "Nenhum"), o.get("cookies_file", ""))
        self._status(job, "Procurando imagens…")
        try:
            items = image_downloader.fetch_images(job.url, job.platform, *cookies)
        except (ImportError, AttributeError, TypeError):
            # gallery-dl com API diferente da esperada: deixa ele baixar o post inteiro sozinho.
            if job.platform in ("instagram", "twitter"):
                self._status(job, "Baixando via gallery-dl…")
                return image_downloader.download_social_direct(job.url, o["dest_dir"], *cookies)
            raise
        if job.cancel_event.is_set():
            raise DownloadCancelled()
        if not items:
            raise UserError("Nenhuma imagem encontrada neste link.")

        single_direct = len(items) == 1 and job.platform == "image"
        if o.get("select_images", True) and not single_direct:
            self._status(job, f"{len(items)} imagem(ns) encontrada(s) — aguardando sua seleção…")
            chosen = self._selector(items, job.url, job.cancel_event)
            if not chosen:
                raise DownloadCancelled()
            items = chosen

        host = urlparse(job.url).hostname or "imagens"
        tag = job.platform if job.platform in ("instagram", "twitter") else host.replace("www.", "")
        return image_downloader.download_images(
            items,
            o["dest_dir"],
            on_progress=lambda f, t: self._progress(job, f, t),
            on_status=lambda t: self._status(job, t),
            cancel_event=job.cancel_event,
            folder_name=f"{tag}_{time.strftime('%Y%m%d_%H%M%S')}",
        )
