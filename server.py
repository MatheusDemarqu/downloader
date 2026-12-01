"""
server.py — versão SITE do Baixador de Mídia (Flask).

    python server.py        ->  abra http://127.0.0.1:5000

Reaproveita os mesmos módulos do programa de desktop (yt-dlp, gallery-dl...).
Os arquivos são baixados NO SERVIDOR (pasta ./downloads) e o navegador recebe
um botão "Salvar" quando termina.

ATENÇÃO: por padrão só aceita conexões da própria máquina (127.0.0.1). Se for
colocar online, acrescente login, limite de uso e proteção contra SSRF antes.
"""
from __future__ import annotations

import os
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

import requests
from flask import Flask, Response, jsonify, request, send_file, send_from_directory

import image_downloader as imgs
import video_downloader as vids
from download_manager import STATUS_CANCELLED, STATUS_DONE, STATUS_ERROR, STATUS_QUEUED, STATUS_RUNNING, Job
from utils import DownloadCancelled, detect_platform, extract_urls, friendly_error

BASE = Path(__file__).resolve().parent
DL_DIR = Path(os.environ.get("DL_DIR", BASE / "downloads"))
app = Flask(__name__, static_folder=str(BASE / "web"), static_url_path="")
jobs: dict[int, Job] = {}
pool = ThreadPoolExecutor(max_workers=int(os.environ.get("WORKERS", 2)))


def run(job: Job) -> None:
    """Executa um job em thread de fundo."""
    if job.cancel_event.is_set():
        return
    job.status = STATUS_RUNNING
    o = job.options
    dest = DL_DIR / f"{int(time.time())}_{job.id}"

    def prog(frac, text):
        job.progress, job.message = frac, text

    try:
        if job.mode == "image":
            items = [imgs.ImageItem(**i) for i in o.get("items") or []]
            if not items:
                items = imgs.fetch_images(job.url, job.platform, o["cookies_browser"])
            res = imgs.download_images(items, str(dest), prog, lambda t: setattr(job, "message", t), job.cancel_event)
        else:
            res = vids.download_video(
                job.url, str(dest), o["quality"], o["audio_only"], o["playlist"], job.platform,
                o["cookies_browser"], "", prog, lambda t: setattr(job, "message", t),
                lambda t: setattr(job, "title", t), job.cancel_event,
            )
        job.title = res.title or job.title
        o["result"] = res.files
        job.progress, job.status, job.message = 1.0, STATUS_DONE, res.summary
    except DownloadCancelled:
        job.status, job.message = STATUS_CANCELLED, "Cancelado."
    except Exception as exc:  # noqa: BLE001
        if job.cancel_event.is_set():
            job.status, job.message = STATUS_CANCELLED, "Cancelado."
        else:
            job.status, job.message = STATUS_ERROR, friendly_error(exc)


def as_dict(job: Job) -> dict:
    return dict(id=job.id, url=job.url, title=job.title, mode=job.mode, platform=job.platform,
                status=job.status, progress=job.progress, message=job.message,
                ready=job.status == STATUS_DONE and bool(job.options.get("result")))


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.post("/api/scan")
def scan():
    """Lista as imagens de um link para o usuário escolher no navegador."""
    d = request.get_json(force=True)
    url, platform = d.get("url", ""), detect_platform(d.get("url", ""))
    try:
        items = imgs.fetch_images(url, platform, d.get("cookies_browser", "Nenhum"))
    except Exception as exc:  # noqa: BLE001
        return jsonify(error=friendly_error(exc)), 400
    return jsonify(items=[asdict(i) for i in items], direct=platform == "image")


@app.post("/api/jobs")
def create_jobs():
    d = request.get_json(force=True)
    urls = extract_urls(d.get("url", ""))
    if not urls:
        return jsonify(error="Cole um link completo, começando com http:// ou https://"), 400
    for url in urls:
        platform = detect_platform(url)
        mode = "image" if d.get("mode") == "image" or platform == "image" else "video"
        opts = dict(quality=d.get("quality", "Melhor disponível"), audio_only=bool(d.get("audio_only")),
                    playlist=bool(d.get("playlist")), cookies_browser=d.get("cookies_browser", "Nenhum"),
                    items=d.get("items") if len(urls) == 1 else None)
        job = Job(url=url, mode=mode, platform=platform, options=opts)
        jobs[job.id] = job
        pool.submit(run, job)
    return jsonify(ok=True)


@app.get("/api/jobs")
def list_jobs():
    return jsonify([as_dict(j) for j in sorted(jobs.values(), key=lambda j: -j.id)])


@app.post("/api/jobs/<int:job_id>/cancel")
def cancel(job_id: int):
    job = jobs.get(job_id)
    if job and not job.finished:
        job.cancel_event.set()
        if job.status == STATUS_QUEUED:
            job.status, job.message = STATUS_CANCELLED, "Cancelado."
    return jsonify(ok=True)


@app.get("/api/jobs/<int:job_id>/file")
def get_file(job_id: int):
    job = jobs.get(job_id)
    files = [f for f in (job.options.get("result") if job else None) or [] if os.path.isfile(f)]
    if not files:
        return jsonify(error="Arquivo não encontrado."), 404
    if len(files) == 1:
        return send_file(files[0], as_attachment=True)
    zpath = Path(files[0]).parent / f"baixados_{job_id}.zip"
    if not zpath.exists():
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
            for f in files:
                z.write(f, os.path.basename(f))
    return send_file(zpath, as_attachment=True)


@app.get("/api/thumb")
def thumb():
    """Proxy de miniaturas (muitos sites bloqueiam imagens pedidas direto pelo navegador)."""
    url = request.args.get("url", "")
    if not url.startswith(("http://", "https://")):
        return Response(status=400)
    try:
        r = requests.get(url, headers={**imgs.HEADERS, "Referer": request.args.get("ref") or imgs.origin_of(url)}, timeout=15)
        if r.ok and len(r.content) < 15_000_000:
            return Response(r.content, mimetype=r.headers.get("Content-Type", "image/jpeg"),
                            headers={"Cache-Control": "max-age=3600"})
    except requests.RequestException:
        pass
    return Response(status=404)


if __name__ == "__main__":
    DL_DIR.mkdir(parents=True, exist_ok=True)
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5000)), threaded=True)
