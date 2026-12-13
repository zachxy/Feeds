"""Feeds Translate: a LibreTranslate-compatible /translate endpoint on a free
Hugging Face Space, using Argos Translate on the CPU."""
import os
import threading

import spaces  # must come before anything that touches torch / CUDA
import gradio as gr
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from langdetect import DetectorFactory, detect

import argostranslate.package
import argostranslate.translate

DetectorFactory.seed = 0
TARGET = "en"
SOURCES = [s for s in os.environ.get(
    "SOURCES", "fr,es,de,it,pt,nl,pl,ru,uk,ar,zh,ja,ko,tr,sv").split(",") if s]
MAX_CHARS = int(os.environ.get("MAX_CHARS", "20000"))
API_KEY = os.environ.get("API_KEY", "")

_ready = threading.Event()
_installed = set()
_lock = threading.Lock()


def _install():
    """Download the from-X-to-English models once, at start-up."""
    argostranslate.package.update_package_index()
    available = argostranslate.package.get_available_packages()
    for src in SOURCES:
        pkg = next((p for p in available
                    if p.from_code == src and p.to_code == TARGET), None)
        if pkg is None:
            continue
        try:
            argostranslate.package.install_from_path(pkg.download())
            _installed.add(src)
        except Exception as e:  # one bad model shouldn't stop the rest
            print(f"could not install {src}->{TARGET}: {e}", flush=True)
    _ready.set()
    print(f"ready: {sorted(_installed)}", flush=True)


threading.Thread(target=_install, daemon=True).start()


def _detect(text):
    try:
        code = detect(text).split("-")[0]
    except Exception:
        return None
    return {"zh-cn": "zh", "zh-tw": "zh"}.get(code, code)


def translate_one(text, source):
    if not text or not text.strip():
        return text
    src = source if source and source != "auto" else _detect(text)
    if src == TARGET:
        return text
    if src not in _installed:
        raise ValueError(f"can't translate from {src!r}")
    with _lock:  # CTranslate2 is fine threaded, but keep memory steady
        return argostranslate.translate.translate(text, src, TARGET)


api = FastAPI()


@api.get("/languages")
def languages():
    return [{"code": c, "name": c, "targets": [TARGET]} for c in sorted(_installed)]


@api.get("/health")
def health():
    return {"ready": _ready.is_set(), "languages": sorted(_installed)}


@api.post("/translate")
async def translate(request: Request):
    try:
        body = await request.json()
    except Exception:
        form = await request.form()
        body = dict(form)
    if API_KEY and body.get("api_key") != API_KEY:
        return JSONResponse({"error": "invalid api_key"}, status_code=403)
    if body.get("target", TARGET) != TARGET:
        return JSONResponse({"error": "only target 'en' is supported"}, status_code=400)
    q = body.get("q")
    many = isinstance(q, list)
    texts = q if many else [q or ""]
    if not all(isinstance(t, str) for t in texts):
        return JSONResponse({"error": "q must be text or a list of text"}, status_code=400)
    if sum(len(t) for t in texts) > MAX_CHARS:
        return JSONResponse({"error": f"at most {MAX_CHARS} characters"}, status_code=400)
    if not _ready.wait(timeout=25):
        return JSONResponse({"error": "still loading language models"}, status_code=503)
    try:
        out = [translate_one(t, body.get("source", "auto")) for t in texts]
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"translatedText": out if many else out[0]}


@spaces.GPU(duration=1)
def _unused_gpu_hook():
    """ZeroGPU Spaces must declare one GPU function. This one is never called,
    so the Space never asks for a GPU."""
    return None


def demo_translate(text, source):
    if not _ready.wait(timeout=60):
        return "Still loading language models, try again in a minute."
    try:
        return translate_one(text, source)
    except ValueError as e:
        return str(e)


with gr.Blocks(title="Feeds Translate") as demo:
    gr.Markdown("# Feeds Translate\nTranslate into English with Argos Translate "
                "(no AI chat model). The Feeds site uses the `/translate` endpoint.")
    src = gr.Dropdown(["auto"] + SOURCES, value="auto", label="from")
    inp = gr.Textbox(label="text", lines=4, value="Neige attendue samedi sur le Comminges.")
    out = gr.Textbox(label="English", lines=4)
    gr.Button("translate").click(demo_translate, [inp, src], out, api_name=False)

app = gr.mount_gradio_app(api, demo, path="/")

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=7860)
