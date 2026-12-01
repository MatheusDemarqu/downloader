"""
gui.py — interface gráfica (CustomTkinter, tema escuro).

Regras de ouro deste arquivo:
  * Só a thread principal mexe nos widgets.
  * As threads de download avisam a interface por filas (queue):
      - manager.events   -> "o job X mudou, redesenhe a linha dele"
      - _ui_requests     -> "abra a janela de seleção de imagens"
"""
from __future__ import annotations

import io
import os
import queue
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox
from typing import Optional

import customtkinter as ctk
import requests
from PIL import Image

from config import BROWSERS, MODES, QUALITIES, Config
from download_manager import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_ERROR,
    STATUS_QUEUED,
    STATUS_RUNNING,
    DownloadManager,
    Job,
)
from image_downloader import HEADERS, ImageItem, origin_of
from utils import PLATFORM_NAMES, detect_platform, extract_urls, find_binary, open_in_explorer, shorten

GREEN = "#5fd38d"
RED = "#ff6b6b"
GRAY = "gray65"


# =========================================================================== #
# Janela de seleção de imagens
# =========================================================================== #
class ImageSelectionDialog(ctk.CTkToplevel):
    COLUMNS = 4
    THUMB = 140

    def __init__(self, master, items: list[ImageItem], source_url: str, on_done) -> None:
        super().__init__(master)
        self.title("Escolha as imagens para baixar")
        self.geometry("880x660")
        self.minsize(640, 480)
        self.items = items
        self._on_done = on_done
        self._finished = False
        self._alive = True
        self._thumbs: "queue.Queue[tuple[int, Optional[Image.Image]]]" = queue.Queue()
        self._executor = ThreadPoolExecutor(max_workers=4)
        self.vars: list[tk.BooleanVar] = []
        self.thumb_labels: list[ctk.CTkLabel] = []

        # barra superior
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(12, 4))
        self.count_lbl = ctk.CTkLabel(top, text="")
        self.count_lbl.pack(side="left")
        ctk.CTkButton(top, text="Desmarcar todas", width=130, fg_color="gray30",
                      hover_color="gray25", command=lambda: self._set_all(False)).pack(side="right", padx=(6, 0))
        ctk.CTkButton(top, text="Marcar todas", width=110, command=lambda: self._set_all(True)).pack(side="right")

        # grade com miniaturas
        grid = ctk.CTkScrollableFrame(self)
        grid.pack(fill="both", expand=True, padx=12, pady=6)
        for c in range(self.COLUMNS):
            grid.grid_columnconfigure(c, weight=1)
        for i, item in enumerate(items):
            card = ctk.CTkFrame(grid)
            card.grid(row=i // self.COLUMNS, column=i % self.COLUMNS, padx=6, pady=6, sticky="nsew")
            lbl = ctk.CTkLabel(card, text="carregando…", width=self.THUMB, height=self.THUMB, text_color=GRAY)
            lbl.pack(padx=6, pady=(6, 2))
            var = tk.BooleanVar(value=True)
            ctk.CTkCheckBox(card, text=shorten(item.name, 18), variable=var,
                            command=self._update_count).pack(padx=8, pady=(2, 8), anchor="w")
            self.vars.append(var)
            self.thumb_labels.append(lbl)
            self._executor.submit(self._load_thumb, i, item)

        # barra inferior
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.pack(fill="x", padx=12, pady=(4, 12))
        ctk.CTkButton(bottom, text="Cancelar", width=110, fg_color="gray30", hover_color="gray25",
                      command=self.cancel).pack(side="right", padx=(8, 0))
        self.ok_btn = ctk.CTkButton(bottom, text="Baixar selecionadas", command=self._confirm)
        self.ok_btn.pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self._update_count()
        self.after(150, self._modal)
        self.after(150, self._poll_thumbs)

    # ---- miniaturas ---------------------------------------------------------- #
    def _load_thumb(self, index: int, item: ImageItem) -> None:
        """Roda em thread de fundo: baixa e reduz a imagem; a tela é atualizada depois."""
        try:
            referer = item.referer or origin_of(item.url)
            r = requests.get(item.url, headers={**HEADERS, "Referer": referer}, timeout=15)
            r.raise_for_status()
            img = Image.open(io.BytesIO(r.content))
            img.load()
            img.thumbnail((self.THUMB, self.THUMB))
            self._thumbs.put((index, img.convert("RGB")))
        except Exception:  # noqa: BLE001 — formato sem suporte, link quebrado etc.
            self._thumbs.put((index, None))

    def _poll_thumbs(self) -> None:
        if not self._alive:
            return
        try:
            while True:
                index, img = self._thumbs.get_nowait()
                label = self.thumb_labels[index]
                if img is not None:
                    ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
                    label.configure(image=ctk_img, text="")
                    label.image = ctk_img  # mantém referência (senão o Python apaga a imagem)
                else:
                    label.configure(text="sem prévia")
        except queue.Empty:
            pass
        self.after(150, self._poll_thumbs)

    # ---- seleção --------------------------------------------------------------- #
    def _modal(self) -> None:
        try:
            self.transient(self.master)
            self.grab_set()
            self.focus_force()
        except tk.TclError:
            pass

    def _set_all(self, value: bool) -> None:
        for var in self.vars:
            var.set(value)
        self._update_count()

    def _selected(self) -> list[ImageItem]:
        return [it for it, var in zip(self.items, self.vars) if var.get()]

    def _update_count(self) -> None:
        n = len(self._selected())
        self.count_lbl.configure(text=f"{n} de {len(self.items)} selecionada(s)")
        self.ok_btn.configure(text=f"Baixar selecionadas ({n})", state="normal" if n else "disabled")

    def _confirm(self) -> None:
        self._finish(self._selected())

    def cancel(self) -> None:
        self._finish(None)

    def _finish(self, result: Optional[list[ImageItem]]) -> None:
        if self._finished:
            return
        self._finished = True
        self._alive = False
        self._executor.shutdown(wait=False, cancel_futures=True)
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self._on_done(result)
        self.destroy()


# =========================================================================== #
# Uma linha da lista de downloads
# =========================================================================== #
class JobRow(ctk.CTkFrame):
    def __init__(self, master, job: Job, on_cancel, on_open, on_retry) -> None:
        super().__init__(master, corner_radius=8)
        self.job = job
        self._on_cancel, self._on_open, self._on_retry = on_cancel, on_open, on_retry
        self.grid_columnconfigure(0, weight=1)

        self.title_lbl = ctk.CTkLabel(self, text="", anchor="w", font=ctk.CTkFont(weight="bold"))
        self.title_lbl.grid(row=0, column=0, sticky="ew", padx=(12, 6), pady=(8, 0))
        self.info_lbl = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=620)
        self.info_lbl.grid(row=1, column=0, sticky="ew", padx=(12, 6), pady=(0, 2))
        self.bar = ctk.CTkProgressBar(self)
        self.bar.set(0)
        self.bar.grid(row=2, column=0, sticky="ew", padx=(12, 6), pady=(0, 10))
        self.btn = ctk.CTkButton(self, width=104, text="")
        self.btn.grid(row=0, column=1, rowspan=3, padx=(6, 12), pady=8)
        self.refresh()

    def refresh(self) -> None:
        job = self.job
        self.title_lbl.configure(text=shorten(job.title or job.url, 85))

        kind = PLATFORM_NAMES.get(job.platform, "")
        if job.mode == "image":
            kind = f"{kind} (imagens)" if kind else "Imagens"
        text = f"{kind}  •  {job.status}"
        if job.message:
            text += f"  •  {job.message}"
        color = {STATUS_DONE: GREEN, STATUS_ERROR: RED}.get(job.status, GRAY)
        self.info_lbl.configure(text=text, text_color=color)

        # barra de progresso só enquanto o job está ativo
        if job.status in (STATUS_QUEUED, STATUS_RUNNING):
            self.bar.grid()
            self.bar.set(job.progress)
        else:
            self.bar.grid_remove()

        # botão muda conforme o estado
        if job.status in (STATUS_QUEUED, STATUS_RUNNING):
            self.btn.configure(text="Cancelar", fg_color="#b04040", hover_color="#8f3232",
                               command=lambda: self._on_cancel(job))
        elif job.status == STATUS_DONE:
            self.btn.configure(text="Abrir pasta", fg_color=("#3a7ebf", "#1f538d"), hover_color=("#325882", "#14375e"),
                               command=lambda: self._on_open(job))
        else:
            self.btn.configure(text="Repetir", fg_color="gray35", hover_color="gray28",
                               command=lambda: self._on_retry(job))


# =========================================================================== #
# Janela principal
# =========================================================================== #
class App(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.cfg = Config()
        self.title("Baixador de Mídia")
        self.geometry("980x760")
        self.minsize(860, 620)

        self._closing = False
        self._ui_requests: "queue.Queue" = queue.Queue()
        self._sel_lock = threading.Lock()
        self._saved_ids: set[int] = set()
        self.rows: dict[int, JobRow] = {}
        self.row_order: list[JobRow] = []  # mais novo primeiro
        self.manager = DownloadManager(self.request_selection, workers=int(self.cfg.get("max_parallel")))

        self._build_ui()
        self._load_history()
        self._apply_mode()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(120, self._poll)

    # ------------------------------------------------------------------ UI --- #
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(5, weight=1)

        # 1) link + botões
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 6))
        top.grid_columnconfigure(0, weight=1)
        self.url_entry = ctk.CTkEntry(top, height=40, placeholder_text="Cole aqui o link (pode colar vários, separados por espaço)")
        self.url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.url_entry.bind("<Return>", lambda e: self._on_download())
        ctk.CTkButton(top, text="Colar", width=80, height=40, fg_color="gray30", hover_color="gray25",
                      command=self._paste).grid(row=0, column=1, padx=(0, 8))
        ctk.CTkButton(top, text="Baixar", width=110, height=40, font=ctk.CTkFont(weight="bold"),
                      command=self._on_download).grid(row=0, column=2)

        # 2) opções
        opts = ctk.CTkFrame(self)
        opts.grid(row=1, column=0, sticky="ew", padx=16, pady=6)
        self.mode_var = tk.StringVar(value=self.cfg.get("mode"))
        self.mode_btn = ctk.CTkSegmentedButton(opts, values=MODES, variable=self.mode_var, command=self._on_mode_change)
        self.mode_btn.grid(row=0, column=0, padx=12, pady=10)

        self.quality_var = tk.StringVar(value=self.cfg.get("quality"))
        self.quality_menu = ctk.CTkOptionMenu(opts, values=QUALITIES, variable=self.quality_var, width=150,
                                              command=lambda v: self._save_options())
        self.quality_menu.grid(row=0, column=1, padx=6)

        self.audio_var = tk.BooleanVar(value=bool(self.cfg.get("audio_only")))
        self.audio_chk = ctk.CTkCheckBox(opts, text="Só áudio (MP3)", variable=self.audio_var, command=self._on_audio_toggle)
        self.audio_chk.grid(row=0, column=2, padx=10)

        self.playlist_var = tk.BooleanVar(value=bool(self.cfg.get("playlist")))
        self.playlist_chk = ctk.CTkCheckBox(opts, text="Playlist do YouTube", variable=self.playlist_var,
                                            command=self._save_options)
        self.playlist_chk.grid(row=0, column=3, padx=10)

        self.select_var = tk.BooleanVar(value=bool(self.cfg.get("select_images")))
        self.select_chk = ctk.CTkCheckBox(opts, text="Escolher imagens antes de baixar", variable=self.select_var,
                                          command=self._save_options)
        self.select_chk.grid(row=0, column=4, padx=10)

        # 3) pasta de destino
        folder = ctk.CTkFrame(self, fg_color="transparent")
        folder.grid(row=2, column=0, sticky="ew", padx=16, pady=2)
        folder.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(folder, text="Salvar em:").grid(row=0, column=0, padx=(4, 8))
        self.folder_lbl = ctk.CTkLabel(folder, text=self.cfg.get("download_dir"), anchor="w", text_color=GRAY)
        self.folder_lbl.grid(row=0, column=1, sticky="ew")
        ctk.CTkButton(folder, text="Escolher pasta", width=120, command=self._choose_folder).grid(row=0, column=2, padx=6)
        ctk.CTkButton(folder, text="Abrir", width=70, fg_color="gray30", hover_color="gray25",
                      command=lambda: self._open_dir(self.cfg.get("download_dir"))).grid(row=0, column=3)

        # 4) login (cookies)
        login = ctk.CTkFrame(self, fg_color="transparent")
        login.grid(row=3, column=0, sticky="ew", padx=16, pady=2)
        ctk.CTkLabel(login, text="Login (Instagram/X/YouTube):").grid(row=0, column=0, padx=(4, 8))
        self.browser_var = tk.StringVar(value=self.cfg.get("cookies_browser"))
        ctk.CTkOptionMenu(login, values=BROWSERS, variable=self.browser_var, width=120,
                          command=lambda v: self._save_options()).grid(row=0, column=1)
        ctk.CTkButton(login, text="cookies.txt…", width=110, fg_color="gray30", hover_color="gray25",
                      command=self._choose_cookies).grid(row=0, column=2, padx=8)
        self.cookies_lbl = ctk.CTkLabel(login, text=self._cookies_text(), text_color=GRAY, anchor="w")
        self.cookies_lbl.grid(row=0, column=3, sticky="w")

        # 5) cabeçalho da lista
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=4, column=0, sticky="ew", padx=16, pady=(12, 0))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="Downloads", font=ctk.CTkFont(size=16, weight="bold"), anchor="w").grid(row=0, column=0, sticky="w")
        ctk.CTkButton(head, text="Limpar concluídos", width=140, fg_color="gray30", hover_color="gray25",
                      command=self._clear_finished).grid(row=0, column=1)

        # 6) lista
        self.list_frame = ctk.CTkScrollableFrame(self)
        self.list_frame.grid(row=5, column=0, sticky="nsew", padx=16, pady=(6, 6))
        self.empty_lbl = ctk.CTkLabel(self.list_frame, text="Nenhum download ainda. Cole um link e clique em Baixar.",
                                      text_color=GRAY)
        self.empty_lbl.pack(pady=30)

        # 7) rodapé: status do FFmpeg
        has_ffmpeg = bool(find_binary("ffmpeg"))
        ffmpeg_text = ("FFmpeg encontrado ✓" if has_ffmpeg else
                       "⚠ FFmpeg não encontrado — vídeos em 1080p+ e MP3 precisam dele (veja o README)")
        ctk.CTkLabel(self, text=ffmpeg_text, text_color=GREEN if has_ffmpeg else "#e0a030",
                     anchor="w").grid(row=6, column=0, sticky="ew", padx=20, pady=(0, 10))

    # --------------------------------------------------------- opções/config --- #
    def _cookies_text(self) -> str:
        path = self.cfg.get("cookies_file")
        return shorten(os.path.basename(path), 40) if path else "(nenhum arquivo selecionado)"

    def _save_options(self, *_args) -> None:
        self.cfg.update(
            mode=self.mode_var.get(),
            quality=self.quality_var.get(),
            audio_only=bool(self.audio_var.get()),
            playlist=bool(self.playlist_var.get()),
            select_images=bool(self.select_var.get()),
            cookies_browser=self.browser_var.get(),
        )

    def _on_mode_change(self, _value=None) -> None:
        self._apply_mode()
        self._save_options()

    def _on_audio_toggle(self) -> None:
        self._apply_mode()
        self._save_options()

    def _apply_mode(self) -> None:
        """Ativa/desativa os controles conforme o modo (Vídeo ou Imagens)."""
        is_video = self.mode_var.get() == "Vídeo"
        on, off = "normal", "disabled"
        self.audio_chk.configure(state=on if is_video else off)
        self.playlist_chk.configure(state=on if is_video else off)
        self.quality_menu.configure(state=on if is_video and not self.audio_var.get() else off)
        self.select_chk.configure(state=off if is_video else on)

    def _choose_folder(self) -> None:
        folder = filedialog.askdirectory(initialdir=self.cfg.get("download_dir"), title="Escolha a pasta de destino")
        if folder:
            folder = os.path.normpath(folder)
            self.cfg.set("download_dir", folder)
            self.folder_lbl.configure(text=folder)

    def _choose_cookies(self) -> None:
        path = filedialog.askopenfilename(title="Selecione o cookies.txt",
                                          filetypes=[("cookies.txt", "*.txt"), ("Todos os arquivos", "*.*")])
        if path:
            self.cfg.set("cookies_file", path)
            self.cookies_lbl.configure(text=self._cookies_text())

    def _open_dir(self, path: str) -> None:
        os.makedirs(path, exist_ok=True)
        open_in_explorer(path)

    def _paste(self) -> None:
        try:
            text = self.clipboard_get()
        except tk.TclError:
            messagebox.showinfo("Área de transferência vazia", "Copie um link primeiro.")
            return
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, " ".join(text.split()))  # várias linhas viram uma só, separadas por espaço

    # ------------------------------------------------------------ downloads --- #
    def _on_download(self) -> None:
        urls = extract_urls(self.url_entry.get())
        if not urls:
            messagebox.showwarning("Link inválido", "Cole um link completo, começando com http:// ou https://")
            return
        dest = self.cfg.get("download_dir")
        try:
            os.makedirs(dest, exist_ok=True)
        except OSError:
            messagebox.showerror("Pasta inválida", "Não consegui criar a pasta de destino. Escolha outra pasta.")
            return

        options = dict(
            dest_dir=dest,
            quality=self.quality_var.get(),
            audio_only=bool(self.audio_var.get()),
            playlist=bool(self.playlist_var.get()),
            select_images=bool(self.select_var.get()),
            cookies_browser=self.browser_var.get(),
            cookies_file=self.cfg.get("cookies_file"),
        )
        for url in urls:
            self._enqueue(url, options)
        self.url_entry.delete(0, "end")

    def _enqueue(self, url: str, options: dict, mode: Optional[str] = None) -> None:
        platform = detect_platform(url)
        if mode is None:
            # link direto de imagem sempre vai pelo caminho de imagens, mesmo no modo Vídeo
            mode = "image" if (self.mode_var.get() == "Imagens" or platform == "image") else "video"
        job = Job(url=url, mode=mode, platform=platform, options=dict(options))
        self._add_row(job)
        self.manager.submit(job)

    def _retry(self, job: Job) -> None:
        self._enqueue(job.url, job.options, job.mode)

    def _cancel(self, job: Job) -> None:
        self.manager.cancel(job)

    def _open_job(self, job: Job) -> None:
        open_in_explorer(job.path or job.options.get("dest_dir", ""))

    # ------------------------------------------------------ lista / histórico --- #
    def _add_row(self, job: Job, at_top: bool = True) -> None:
        self.empty_lbl.pack_forget()
        row = JobRow(self.list_frame, job, self._cancel, self._open_job, self._retry)
        if at_top and self.row_order:
            row.pack(fill="x", padx=4, pady=4, before=self.row_order[0])
            self.row_order.insert(0, row)
        else:
            row.pack(fill="x", padx=4, pady=4)
            self.row_order.append(row)
        self.rows[job.id] = row

    def _load_history(self) -> None:
        # o arquivo guarda do mais antigo para o mais novo; mostramos o mais novo em cima
        for item in reversed(self.cfg.load_history()):
            try:
                job = Job(url=item["url"], mode=item.get("mode", "video"), platform=detect_platform(item["url"]),
                          status=item.get("status", STATUS_DONE), title=item.get("title", ""),
                          path=item.get("path", ""), message=item.get("message", ""), progress=1.0,
                          options={"dest_dir": os.path.dirname(item.get("path", "")) or self.cfg.get("download_dir")})
            except (KeyError, TypeError):
                continue
            if job.status in (STATUS_QUEUED, STATUS_RUNNING):
                job.status, job.message = STATUS_CANCELLED, "Interrompido ao fechar o programa."
            self._saved_ids.add(job.id)
            self._add_row(job, at_top=False)

    def _record_history(self, job: Job) -> None:
        self._saved_ids.add(job.id)
        history = self.cfg.load_history()
        history.append({
            "url": job.url, "mode": job.mode, "status": job.status, "title": job.title,
            "path": job.path, "message": job.message, "when": time.strftime("%Y-%m-%d %H:%M"),
            "options": {"dest_dir": job.options.get("dest_dir", "")},
        })
        self.cfg.save_history(history)

    def _clear_finished(self) -> None:
        keep = []
        for row in self.row_order:
            if row.job.finished:
                row.destroy()
                self.rows.pop(row.job.id, None)
            else:
                keep.append(row)
        self.row_order = keep
        self.cfg.save_history([])
        if not self.row_order:
            self.empty_lbl.pack(pady=30)

    # ---------------------------------------------- comunicação com as threads --- #
    def _poll(self) -> None:
        """Roda a cada ~120 ms na thread da interface."""
        changed: dict[int, Job] = {}
        try:
            while True:
                job = self.manager.events.get_nowait()
                changed[job.id] = job
        except queue.Empty:
            pass
        for job in changed.values():
            row = self.rows.get(job.id)
            if row:
                row.refresh()
            if job.finished and job.id not in self._saved_ids:
                self._record_history(job)

        try:
            while True:
                self._ui_requests.get_nowait()()
        except queue.Empty:
            pass
        if not self._closing:
            self.after(120, self._poll)

    def request_selection(self, items: list[ImageItem], url: str, cancel_event: threading.Event):
        """
        Chamada pela THREAD de download: pede à interface para abrir a janela de seleção
        e espera a resposta. Só uma janela por vez (várias imagens-jobs entram em fila).
        """
        with self._sel_lock:
            if cancel_event.is_set() or self._closing:
                return None
            holder: dict = {}
            done = threading.Event()

            def on_done(result):
                holder["result"] = result
                done.set()

            def open_dialog():
                holder["dialog"] = ImageSelectionDialog(self, items, url, on_done)

            self._ui_requests.put(open_dialog)
            while not done.wait(0.25):
                if cancel_event.is_set() or self._closing:
                    # fecha a janela (na thread da interface) se o job foi cancelado
                    self._ui_requests.put(lambda: holder["dialog"].cancel() if "dialog" in holder else None)
            return holder.get("result")

    # ------------------------------------------------------------- encerrar --- #
    def _on_close(self) -> None:
        active = [r for r in self.row_order if not r.job.finished]
        if active and not messagebox.askyesno("Downloads em andamento",
                                              f"Há {len(active)} download(s) em andamento. Deseja sair mesmo assim?"):
            return
        self._closing = True
        self.manager.shutdown()
        self.destroy()
