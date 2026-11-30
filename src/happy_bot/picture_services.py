"""Asking an image service for a picture: one client per kind of service the ``pictures`` settings name.

pictures.py ``generate`` calls ``make(pictures, prompt, (width, height), inputs)``; ``inputs`` are the
bytes of pictures to change (empty: a new picture). It returns ``[(picture bytes, cost or None)]``: the
cost in US dollars when the service's reply allows counting it exactly, else None (pictures.py then
uses the user's ``price``). ``check`` tests an address and key without making a picture. Every request
blocks the caller until the service answers, at most ``LOCAL_TIMEOUT`` for the user's own generator
(a first picture loads the model) and ``ONLINE_TIMEOUT`` online. A failure raises
``pictures.PictureError`` in words the user can act on; the key is never part of a message.

The services (checked against their documentation on 2026-11-29):

- ``local`` and ``openai``: the OpenAI images API, ``POST /v1/images/generations`` (JSON) and
  ``/v1/images/edits`` (multipart, ``image[]``), answering ``data[].b64_json``. Happy Bot's own
  stable-diffusion.cpp server (picture_setup.py), the user's own one, LocalAI and OpenAI itself speak
  it. Happy Bot's own generator is asked for its model's own picture size (``local_size``: 768 or 512
  pixels for the compact and tiny models, from the reviewed list). OpenAI's reply carries ``usage`` (text and image tokens in and out), priced by ``OPENAI_RATES``;
  for OpenAI itself ``quality`` is ``medium``, so a picture costs about $0.05, not $0.21.
- ``google``: Gemini's image models through ``generateContent`` (``x-goog-api-key``), the prompt and any
  pictures to change as parts, ``responseModalities: ["IMAGE"]``; the picture is an ``inlineData`` part.
  ``usageMetadata`` is priced by ``GOOGLE_RATES`` (images out, everything else in, thinking as text).
- ``openrouter``: its Images API, ``POST /api/v1/images``, pictures to change as ``input_references``;
  the reply's ``usage.cost`` is the cost.
- Quality (pictures.py ``quality``): ``higher`` asks OpenAI for ``high``, Google and OpenRouter for 2K,
  AUTOMATIC1111 and ComfyUI for 50 steps instead of 25, and Happy Bot's own generator for twice its
  model's steps (``local_steps``, stable-diffusion.cpp's per-picture settings inside the prompt).
- ``comfyui``: ComfyUI's own API: the default text-to-image graph (or, to change a picture, upload it
  and encode it, at ``EDIT_STRENGTH``) on the checkpoint named in ``model`` or the first one ComfyUI has,
  queued with ``POST /prompt`` and fetched from ``/history`` and ``/view`` when done. Suits Stable
  Diffusion 1.5 and SDXL checkpoints; other model families need their own graphs.
- ``automatic1111``: AUTOMATIC1111 and Forge, ``/sdapi/v1/txt2img`` and ``img2img``.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request

from . import network
from .pictures import PictureError

LOCAL_TIMEOUT = 900
ONLINE_TIMEOUT = 240
MAX_REPLY_BYTES = 64 * 1024 * 1024
EDIT_STRENGTH = 0.6
DEFAULT_MODELS = {"openai": "gpt-image-2", "google": "gemini-nano-banana-2.1", "openrouter": "openai/gpt-image-2"}
# USD per million tokens: (text in, image in, image out, text out), from OpenAI's pricing page.
OPENAI_RATES = {"gpt-image-2": (5.0, 8.0, 30.0, 0.0), "gpt-image-1.5": (5.0, 8.0, 32.0, 10.0),
                "chatgpt-image-latest": (5.0, 8.0, 32.0, 10.0), "gpt-image-1-mini": (2.0, 2.5, 8.0, 0.0)}
# USD per million tokens: (input, image out, text and thinking out), from the Gemini API pricing page.
GOOGLE_RATES = {"gemini-nano-banana-2.1": (1.5, 30.0, 7.5), "gemini-3.1-flash-image": (0.5, 60.0, 3.0),
                "gemini-3.1-flash-lite-image": (0.25, 30.0, 1.5), "gemini-3-pro-image": (2.0, 120.0, 12.0)}


def _timeout(pictures: dict[str, Any]) -> int:
    return LOCAL_TIMEOUT if pictures.get("own_server") else ONLINE_TIMEOUT


def _send(pictures: dict[str, Any], request: Request, timeout: int | None = None) -> bytes:
    try:
        with network.urlopen(request, timeout=timeout or _timeout(pictures),
                             public=not pictures.get("own_server")) as reply:
            data = reply.read(MAX_REPLY_BYTES + 1)
    except HTTPError as error:
        with error:
            detail = _error_text(error.read(20_000))
        if error.code in (401, 403):
            raise PictureError("The image service did not accept the key. Check it in the setup wizard's Image "
                               "generation step." + (f" ({detail})" if detail else "")) from error
        if error.code == 402:
            raise PictureError("The image service says the account has no credit left." +
                               (f" ({detail})" if detail else "")) from error
        if error.code == 429:
            raise PictureError("The image service is busy or the account's limit was reached; try again later.") from error
        raise PictureError(f"The image service could not make the picture ({error.code}"
                           + (f": {detail}" if detail else "") + ").") from error
    except (URLError, OSError, ValueError) as error:
        reason = getattr(error, "reason", error)
        raise PictureError(f"The image service did not answer at {pictures.get('url')}: {reason}.") from error
    if len(data) > MAX_REPLY_BYTES:
        raise PictureError("The image service's answer was too large.")
    return data


def _error_text(raw: bytes) -> str:
    try:
        found = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace").strip()[:200]
    error = found.get("error", found) if isinstance(found, dict) else found
    if isinstance(error, dict):
        error = error.get("message") or error.get("error") or (json.dumps(error)[:200] if error else "")
    return str(error or "")[:300]


def _json(pictures: dict[str, Any], url: str, body: Any = None, headers: dict[str, str] | None = None,
          method: str | None = None, timeout: int | None = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = Request(url, data=data, method=method or ("POST" if data is not None else "GET"),
                      headers={"Accept": "application/json", **({"Content-Type": "application/json"} if data else {}),
                               **(headers or {})})
    return _parse(_send(pictures, request, timeout))


def _parse(raw: bytes) -> Any:
    """A JSON answer (``_send`` already turned errors into ``PictureError``, itself a ``ValueError``)."""
    try:
        return json.loads(raw or b"null")
    except ValueError as error:
        raise PictureError("The image service answered with something that is not JSON.") from error


def _bearer(pictures: dict[str, Any]) -> dict[str, str]:
    key = pictures.get("api_key") or ""
    return {"Authorization": f"Bearer {key}"} if key else {}


def _multipart(fields: dict[str, str], files: list[tuple[str, str, bytes]]) -> tuple[bytes, str]:
    boundary = "happybot" + secrets.token_hex(12)
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for name, filename, data in files:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                     f"Content-Type: {_mime(data)}\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _mime(data: bytes) -> str:
    return "image/jpeg" if data.startswith(b"\xff\xd8") else "image/webp" if data.startswith(b"RIFF") else "image/png"


def _data_url(data: bytes) -> str:
    return f"data:{_mime(data)};base64," + base64.b64encode(data).decode()


def _decode(value: Any) -> bytes:
    if not isinstance(value, str) or not value:
        raise PictureError("The image service answered without a picture.")
    if value.startswith("data:"):
        value = value.split(",", 1)[-1]
    try:
        return base64.b64decode(value, validate=False)
    except ValueError as error:
        raise PictureError("The image service sent a picture that could not be read.") from error


def _aspect(size: tuple[int, int]) -> str:
    width, height = size
    return "1:1" if width == height else "3:2" if width > height else "2:3"


# --- The OpenAI images API (Happy Bot's generator, the user's own servers, OpenAI) -------------------

def _openai_cost(model: str, usage: Any) -> float | None:
    rates = next((rate for name, rate in OPENAI_RATES.items() if model == name or model.startswith(name + "-")), None)
    if model.startswith("gpt-image-2"):
        rates = OPENAI_RATES["gpt-image-2"]
    if not rates or not isinstance(usage, dict):
        return None
    details_in = usage.get("input_tokens_details") or {}
    details_out = usage.get("output_tokens_details") or {}
    text_in = details_in.get("text_tokens", usage.get("input_tokens", 0) - details_in.get("image_tokens", 0))
    image_out = details_out.get("image_tokens", usage.get("output_tokens", 0))
    text_out = details_out.get("text_tokens", 0)
    return (text_in * rates[0] + details_in.get("image_tokens", 0) * rates[1] + image_out * rates[2]
            + text_out * rates[3]) / 1e6


def is_openai(url: str) -> bool:
    """Whether ``url`` is OpenAI's own API (asked for ``medium`` quality, and priced from its ``usage``)."""
    return network.same_origin(url, "https://api.openai.com")


def _openai(pictures: dict[str, Any], prompt: str, size: tuple[int, int], inputs: list[bytes]) -> list[tuple[bytes, float | None]]:
    base = pictures["url"].rstrip("/")
    base = base if base.endswith("/v1") else base + "/v1"
    model = pictures.get("model") or ("" if pictures.get("own_server") else DEFAULT_MODELS["openai"])
    official = is_openai(base)
    fields = {"prompt": prompt, "n": "1", "size": f"{size[0]}x{size[1]}", **({"model": model} if model else {}),
              **({"quality": "high" if higher(pictures) else "medium"} if official else {})}
    if inputs:
        body, kind = _multipart(fields, [("image[]", f"picture-{n}.png", data) for n, data in enumerate(inputs)])
        request = Request(base + "/images/edits", data=body, method="POST",
                          headers={"Content-Type": kind, "Accept": "application/json", **_bearer(pictures)})
        found = _parse(_send(pictures, request))
    else:
        found = _json(pictures, base + "/images/generations", {**fields, "n": 1, "output_format": "png"},
                      _bearer(pictures))
    items = (found or {}).get("data") or []
    if not items:
        raise PictureError("The image service answered without a picture.")
    cost = _openai_cost(model, found.get("usage")) if official else None
    pictures_made = []
    for item in items[:1]:
        if item.get("b64_json"):
            pictures_made.append((_decode(item["b64_json"]), cost))
        elif item.get("url"):
            pictures_made.append((_send(pictures, Request(item["url"])), cost))
    return pictures_made


# --- Google Gemini ---------------------------------------------------------------------------------

def _google_cost(model: str, usage: Any) -> float | None:
    rates = GOOGLE_RATES.get(model)
    if not rates or not isinstance(usage, dict):
        return None
    out = usage.get("candidatesTokensDetails") or usage.get("candidates_tokens_details") or []
    image_out = sum(item.get("tokenCount", item.get("token_count", 0)) for item in out
                    if str(item.get("modality", "")).upper() == "IMAGE")
    text_out = usage.get("candidatesTokenCount", 0) - image_out + usage.get("thoughtsTokenCount", 0)
    return (usage.get("promptTokenCount", 0) * rates[0] + image_out * rates[1] + max(0, text_out) * rates[2]) / 1e6


def _google(pictures: dict[str, Any], prompt: str, size: tuple[int, int], inputs: list[bytes]) -> list[tuple[bytes, float | None]]:
    model = pictures.get("model") or DEFAULT_MODELS["google"]
    parts: list[dict[str, Any]] = [{"text": prompt}]
    parts += [{"inline_data": {"mime_type": _mime(data), "data": base64.b64encode(data).decode()}} for data in inputs]
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"responseModalities": ["IMAGE"],
                                 "imageConfig": {"aspectRatio": _aspect(size), "imageSize": "2K" if higher(pictures) else "1K"}}}
    found = _json(pictures, f"{pictures['url'].rstrip('/')}/v1beta/models/{quote(model, safe='')}:generateContent",
                  body, {"x-goog-api-key": pictures.get("api_key") or ""})
    candidates = (found or {}).get("candidates") or []
    for candidate in candidates:
        for part in (candidate.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return [(_decode(inline["data"]), _google_cost(model, found.get("usageMetadata")))]
    reason = candidates[0].get("finishReason") if candidates else (found or {}).get("promptFeedback", {}).get("blockReason")
    raise PictureError("Google did not make the picture" + (f" ({reason})." if reason else "."))


# --- OpenRouter -----------------------------------------------------------------------------------

def _openrouter(pictures: dict[str, Any], prompt: str, size: tuple[int, int], inputs: list[bytes]) -> list[tuple[bytes, float | None]]:
    base = pictures["url"].rstrip("/")
    base = base if base.endswith("/v1") else base + "/v1"
    body: dict[str, Any] = {"model": pictures.get("model") or DEFAULT_MODELS["openrouter"], "prompt": prompt, "n": 1,
                            "aspect_ratio": _aspect(size), "resolution": "2K" if higher(pictures) else "1K",
                            "quality": "high" if higher(pictures) else "medium", "response_format": "b64_json",
                            "output_format": "png"}
    if inputs:
        body["input_references"] = [{"type": "image_url", "image_url": {"url": _data_url(data)}} for data in inputs]
    found = _json(pictures, base + "/images", body, {**_bearer(pictures), "X-Title": "Happy Bot"})
    items = (found or {}).get("data") or []
    if not items:
        raise PictureError("OpenRouter answered without a picture.")
    usage = found.get("usage") or {}
    cost = float(usage["cost"]) if isinstance(usage.get("cost"), (int, float)) else None
    item = items[0]
    data = _decode(item["b64_json"]) if item.get("b64_json") else _send(pictures, Request(item.get("url", "")))
    return [(data, cost)]


# --- AUTOMATIC1111 and Forge ----------------------------------------------------------------------

def _automatic(pictures: dict[str, Any], prompt: str, size: tuple[int, int], inputs: list[bytes]) -> list[tuple[bytes, float | None]]:
    base = pictures["url"].rstrip("/")
    body: dict[str, Any] = {"prompt": prompt, "width": size[0], "height": size[1], "steps": 50 if higher(pictures) else 25,
                            "n_iter": 1}
    if pictures.get("model"):
        body["override_settings"] = {"sd_model_checkpoint": pictures["model"]}
    if inputs:
        body.update(init_images=[base64.b64encode(inputs[0]).decode()], denoising_strength=EDIT_STRENGTH)
    found = _json(pictures, base + ("/sdapi/v1/img2img" if inputs else "/sdapi/v1/txt2img"), body, _bearer(pictures))
    images = (found or {}).get("images") or []
    if not images:
        raise PictureError("AUTOMATIC1111 answered without a picture.")
    return [(_decode(images[0]), None)]


# --- ComfyUI --------------------------------------------------------------------------------------

def _comfy_checkpoint(pictures: dict[str, Any]) -> str:
    if pictures.get("model"):
        return pictures["model"]
    found = _json(pictures, pictures["url"].rstrip("/") + "/object_info/CheckpointLoaderSimple", headers=_bearer(pictures),
                  timeout=30)
    names = (((found or {}).get("CheckpointLoaderSimple") or {}).get("input", {}).get("required", {})
             .get("ckpt_name") or [[]])[0]
    if not names:
        raise PictureError("ComfyUI has no checkpoint (model) to draw with. Add one to ComfyUI's models/checkpoints.")
    return names[0]


def _comfy_graph(checkpoint: str, prompt: str, size: tuple[int, int], uploaded: str, steps: int = 25) -> dict[str, Any]:
    graph: dict[str, Any] = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry, low quality, deformed", "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": size[0], "height": size[1], "batch_size": 1}},
        "5": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
                                                   "latent_image": ["4", 0], "seed": secrets.randbelow(2**31),
                                                   "steps": steps, "cfg": 7.0, "sampler_name": "euler",
                                                   "scheduler": "normal", "denoise": 1.0}},
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": "happy-bot"}},
    }
    if uploaded:
        graph["8"] = {"class_type": "LoadImage", "inputs": {"image": uploaded}}
        graph["9"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["8", 0], "vae": ["1", 2]}}
        graph["5"]["inputs"].update(latent_image=["9", 0], denoise=EDIT_STRENGTH)
        del graph["4"]
    return graph


def _comfy(pictures: dict[str, Any], prompt: str, size: tuple[int, int], inputs: list[bytes]) -> list[tuple[bytes, float | None]]:
    base = pictures["url"].rstrip("/")
    uploaded = ""
    if inputs:
        body, kind = _multipart({"overwrite": "true"}, [("image", f"happy-bot-{secrets.token_hex(4)}.png", inputs[0])])
        request = Request(base + "/upload/image", data=body, method="POST",
                          headers={"Content-Type": kind, **_bearer(pictures)})
        uploaded = (_parse(_send(pictures, request, 60)) or {}).get("name", "")
        if not uploaded:
            raise PictureError("ComfyUI did not accept the picture to change.")
    graph = _comfy_graph(_comfy_checkpoint(pictures), prompt, size, uploaded, 50 if higher(pictures) else 25)
    queued = _json(pictures, base + "/prompt", {"prompt": graph, "client_id": "happy-bot"}, _bearer(pictures), timeout=30)
    job = (queued or {}).get("prompt_id")
    if not job:
        raise PictureError("ComfyUI did not queue the picture: " + json.dumps((queued or {}).get("error", ""))[:200])
    deadline = time.monotonic() + _timeout(pictures)
    while time.monotonic() < deadline:
        history = (_json(pictures, f"{base}/history/{quote(job, safe='')}", headers=_bearer(pictures), timeout=30) or {}).get(job)
        if history and history.get("outputs"):
            for output in history["outputs"].values():
                for image in output.get("images") or []:
                    query = urlencode({"filename": image["filename"], "subfolder": image.get("subfolder", ""),
                                       "type": image.get("type", "output")})
                    return [(_send(pictures, Request(f"{base}/view?{query}", headers=_bearer(pictures)), 60), None)]
            raise PictureError("ComfyUI finished without a picture.")
        if history and (history.get("status") or {}).get("status_str") == "error":
            raise PictureError("ComfyUI could not make the picture; see ComfyUI's log.")
        time.sleep(1)
    raise PictureError("ComfyUI did not finish the picture in time.")


_CLIENTS = {"local": _openai, "openai": _openai, "google": _google, "openrouter": _openrouter,
            "comfyui": _comfy, "automatic1111": _automatic}


def higher(pictures: dict[str, Any]) -> bool:
    return pictures.get("quality") == "higher"


def local_steps(prompt: str, steps: int) -> str:
    """A prompt carrying stable-diffusion.cpp's own per-picture settings (``<sd_cpp_extra_args>``)."""
    return prompt + "<sd_cpp_extra_args>" + json.dumps({"sample_params": {"sample_steps": steps}}) + "</sd_cpp_extra_args>"


def local_size(size: tuple[int, int], side: int) -> tuple[int, int]:
    """A size scaled to a local model's own picture size (``side`` for a square), in steps of 64 pixels."""
    factor = side / 1024
    return tuple(max(256, round(value * factor / 64) * 64) for value in size)


def make(pictures: dict[str, Any], prompt: str, size: tuple[int, int], inputs: list[bytes]) -> list[tuple[bytes, float | None]]:
    """The picture(s) the service made, each with its exact cost in dollars or None."""
    if pictures.get("service") == "local":
        from . import picture_catalog
        model = picture_catalog.model(picture_catalog.catalog(), pictures.get("model", ""))
        if model:
            size = local_size(size, model["picture"])
            if higher(pictures) and model["steps"] > 1:  # a one-step model must stay at one step
                prompt = local_steps(prompt, model["steps"] * 2)
        if inputs and model and not model["edits"]:
            raise PictureError(f"{model['title']} cannot change pictures, only make new ones. Choose a model that "
                               "can (such as FLUX.2 [klein]) in the setup wizard's Image generation step.")
    return _CLIENTS[pictures["service"]](pictures, prompt, size, inputs)


def check(pictures: dict[str, Any]) -> dict[str, Any]:
    """Test the address and key without making a picture: ``{"ok": True, "detail"}``; raises ``PictureError``."""
    service, base = pictures.get("service"), (pictures.get("url") or "").rstrip("/")
    if network.origin(base) is None:
        raise PictureError("Type the service's address, such as http://127.0.0.1:1234.")
    if service in ("local", "openai"):
        found = _json(pictures, (base if base.endswith("/v1") else base + "/v1") + "/models", headers=_bearer(pictures),
                      timeout=20)
        names = [item.get("id") for item in (found or {}).get("data") or [] if isinstance(item, dict)]
        return {"ok": True, "detail": f"{len(names)} model(s) offered"}
    if service == "google":
        model = pictures.get("model") or DEFAULT_MODELS["google"]
        _json(pictures, f"{base}/v1beta/models/{quote(model, safe='')}", headers={"x-goog-api-key": pictures.get("api_key") or ""},
              timeout=20)
        return {"ok": True, "detail": model}
    if service == "openrouter":
        found = _json(pictures, (base if base.endswith("/v1") else base + "/v1") + "/key", headers=_bearer(pictures),
                      timeout=20)
        return {"ok": True, "detail": str(((found or {}).get("data") or {}).get("label") or "key accepted")}
    if service == "comfyui":
        _json(pictures, base + "/system_stats", headers=_bearer(pictures), timeout=20)
        return {"ok": True, "detail": _comfy_checkpoint(pictures)}
    found = _json(pictures, base + "/sdapi/v1/sd-models", headers=_bearer(pictures), timeout=20)
    return {"ok": True, "detail": f"{len(found or [])} model(s)"}
