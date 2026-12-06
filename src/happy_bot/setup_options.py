"""Offline starter suggestions for a computer with no AI services configured.

After the ordinary memory and disk checks, a catalog entry reviewed for this exact shared-memory GPU
(``everyday_rocm_target``, compared with the GPU's ``gfx_target_version``) becomes the everyday
recommendation, unless it keeps part of itself on disk (``ssd_offload``) and the model folder is not on an
SSD (``ssd_check.current_is_ssd``, which identifies the medium and runs no speed test). ``ssd_models``
lists the catalog's SSD-offload models for the wizard.
"""

import math
import os
import json
import time
import re
import platform
import shutil
from pathlib import Path

from . import starter_catalog, system_monitor, voice

GIB = 1024 ** 3
# KFD reports the LLVM targets supported by Ollama's Linux ROCm build as decimal versions.
ROCM_TARGETS = {"90008", "90010", "90402", "90500", "100300", "110000", "110001", "110002",
                "110500", "110501", "120000", "120001"}


def kfd_node(device, sys_root=Path("/sys")):
    """Match the DRM adapter to its AMD compute node, including on eGPUs."""
    card = device.get("id", "").removeprefix("drm:")
    if not card.startswith("card") or not card[4:].isdigit():
        return {}
    render = {p.name for p in (sys_root / "class/drm" / card / "device/drm").glob("renderD*")}
    for path in (sys_root / "class/kfd/kfd/topology/nodes").glob("*/properties"):
        try:
            fields = dict(line.split() for line in path.read_text().splitlines() if len(line.split()) == 2)
            if "renderD" + fields.get("drm_render_minor", "") in render:
                return fields
        except (OSError, ValueError):
            continue
    return {}


def gpu_plan(devices, available):
    """Choose one memory pool. Only dedicated adapters on the same backend can split a model."""
    best = {}
    budget = single = 0
    count = 0
    shared = False
    groups = {}
    for device in devices:
        free = max(0, device["memory_total"] - device["memory_used"]) if (
            device.get("memory_total") is not None and device.get("memory_used") is not None) else 0
        node = kfd_node(device)
        driver = device.get("driver", "")
        shared_free = 0
        backend = ""
        rocm = node.get("gfx_target_version") in ROCM_TARGETS
        if driver == "nvidia" and "CUDA_VISIBLE_DEVICES" in os.environ:
            # UUIDs have stable device identities. Ordinal ordering can differ between
            # nvidia-smi and CUDA, so avoid promising memory from an unknown card.
            visible = os.environ["CUDA_VISIBLE_DEVICES"].split(",")
            if device.get("id") not in (entry.strip() for entry in visible):
                continue
        if driver == "amdgpu" and any(key in os.environ for key in (
                "ROCR_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES", "GPU_DEVICE_ORDINAL")):
            continue
        if rocm and node.get("local_mem_size") == "0" and device.get("shared_used") is not None:
            shared_free = max(0, min(available - 4 * GIB, (device.get("shared_total") or 0) - device["shared_used"]))
            if int(node.get("simd_count", 0)) < 64:
                shared_free = min(shared_free, 12 * GIB)
        elif rocm and driver == "amdgpu" and node.get("local_mem_size", "").isdigit() and int(node["local_mem_size"]) > 0:
            backend = "rocm"
        elif driver == "nvidia":
            try:
                capability = float(device["compute_cap"])
                major = int(device["driver_version"].split(".")[0])
            except (KeyError, ValueError, TypeError, AttributeError):
                capability = major = 0
            if capability >= 5 and major >= (570 if capability <= 6.2 else 550):
                backend = "cuda"
            else:
                free = 0
        else:
            free = 0
        if not best or max(free, shared_free) > budget:
            best, budget, single = device, max(free, shared_free), free
            shared, count = shared_free > free, 1
        if backend and free > GIB:
            groups.setdefault(backend, {})[device["id"]] = (free, device)
    for cards in groups.values():
        if len(cards) < 2:
            continue
        # Leave room for per-device runtime buffers and uneven layer placement.
        combined = sum(free - GIB for free, _ in cards.values())
        if combined > budget:
            single, best = max(cards.values(), key=lambda card: card[0])
            budget, count, shared = combined, len(cards), False
    return best, budget, single, count, shared


def model_downloaded(store, model):
    """Check the manifest and completed blobs in Happy Bot's active Ollama model store."""
    family, tag = model.split(":")
    manifest = store / "manifests" / "registry.ollama.ai" / "library" / family / tag
    try:
        data = json.loads(manifest.read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get("layers"), list) or not data["layers"]:
            return False
        for blob in [data.get("config"), *data["layers"]]:
            if not isinstance(blob, dict) or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(blob.get("digest"))):
                return False
            path = store / "blobs" / blob["digest"].replace(":", "-")
            if not path.is_file() or path.stat().st_size != blob.get("size"):
                return False
        return True
    except (OSError, ValueError):
        return False


def options(root=None, *, refresh=False, force=False, chat_folder=None):
    """What this computer can run, with the catalog's starters. ``chat_folder`` is where local chat would be
    installed (local_chat.root for the user's settings); its drive's free space decides what fits."""
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    memory = system_monitor.memory_info()
    available = memory.get("MemAvailable", 0)
    gpu, budget, vram, gpu_count, shared = gpu_plan(system_monitor.gpu_info(for_setup=True), available)
    # A fresh system has no model store yet. Check its nearest existing parent.
    from . import local_chat
    location = chat_folder or local_chat.root()
    location = next((p for p in (location, *location.parents) if p.is_dir()), Path.home())
    try:
        disk_free = shutil.disk_usage(location).free
    except OSError:
        disk_free = None
    state = starter_catalog.catalog(root, refresh=refresh, force=force)
    store = (chat_folder or local_chat.root()) / "models"
    models = [{**entry, "downloaded": model_downloaded(store, entry["model"])} for entry in state["models"]]
    amd_engine = gpu.get("driver") == "amdgpu" or "radeon" in gpu.get("name", "").lower()
    try:
        engine_bytes = local_chat.runtime_bytes(amd_engine, chat_folder or local_chat.root())
    except local_chat.SetupError:
        engine_bytes = 0
    # Leave staging room for the compressed package and its unpacked libraries.
    model_space = max(0, disk_free - 4 * engine_bytes) if disk_free is not None else None
    result = describe(release, platform.machine(), os.cpu_count() or 1, memory,
                      bool(shutil.which("ollama")), bool(voice.local_speech_engine()), budget, models=models, disk_free=model_space,
                      single_vram=vram if gpu_count > 1 else budget)
    # Apply a reviewed hardware match only after the normal memory and storage fit checks.
    # Identifying the storage medium here does not run the optional SSD speed test.
    target = kfd_node(gpu).get("gfx_target_version") if shared else None
    if target:
        from . import ssd_check
        for entry in result["fitting_models"]:
            if entry.get("everyday_rocm_target") != target or not entry["use_gpu"]:
                continue
            if entry.get("ssd_offload") and not ssd_check.current_is_ssd(location):
                continue
            result["everyday"] = entry
            break
    result["ssd_models"] = [entry["model"] for entry in models if entry.get("ssd_offload")]
    base = starter_catalog.fits(state["feature_thresholds"]["whisper_base"], available, result["threads"], disk_free)
    result.update(speech_model="base" if base else "tiny", amd_engine=amd_engine, engine_download_gb=round(engine_bytes / 1e9, 1),
                  disk_free_gib=round(disk_free / GIB, 1) if disk_free is not None else None)
    result.update(gpu_count=gpu_count, gpu_name=gpu.get("name", ""), gpu_shared=bool(gpu.get("shared_total")),
                  gpu_free_gib=round(vram / GIB, 1), shared_budget=shared, gpu_budget_gib=round(budget / GIB, 1),
                  catalog_checked=state["checked_at"], catalog_source=state["source"],
                  catalog_failed=bool(state.get("update_failed")),
                  catalog_due=time.time() - state["checked_at"] >= starter_catalog.DAY
                              and time.time() - state["attempted_at"] >= 3600)
    return result


def describe(release, arch, threads, memory, ollama, whisper, vram=0, *, models=None, disk_free=None, single_vram=None):
    available = memory.get("MemAvailable")
    total = memory.get("MemTotal")
    supported = arch.lower() in {"x86_64", "amd64", "aarch64", "arm64"} or ollama
    fits = []
    if supported and available is not None:
        if models is None:
            models = starter_catalog.checked(json.loads(starter_catalog.BUNDLED.read_bytes()))
        for entry in models:
            # Reserve space for the managed engine’s KV cache and desktop tool definitions.
            size = entry["download_gb"]
            if disk_free is not None and disk_free < (0 if entry.get("downloaded") else size * 1e9) + GIB:
                continue
            needed = max(entry["memory_gib"] * GIB, size * 1e9 * 1.3 + 3.5 * GIB)
            cpu_fit = bool(entry["cpu_threads"]) and threads >= entry["cpu_threads"] and available >= needed
            gpu_fit = available >= 3 * GIB and vram >= needed and threads >= 2
            if cpu_fit or gpu_fit:
                fits.append({**entry, "memory_gib": math.ceil(needed / GIB), "needs_gpu": not cpu_fit, "use_gpu": gpu_fit,
                             "split_gpu": gpu_fit and single_vram is not None and needed > single_vram})
    # Prefer acceleration when it is available. Preserve the catalog's reviewed
    # preference order within the accelerated and CPU groups.
    fits.sort(key=lambda model: not model["use_gpu"])
    chat = fits[0] if fits else None
    lighter = next((entry for entry in fits[1:] if entry["download_gb"] < chat["download_gb"]), None)
    # Among models with the same hardware fit, offer a substantially smaller one for short
    # questions. Keep catalog preference within the size budget, including tool capability.
    smaller = [entry for entry in fits[1:] if entry["use_gpu"] == chat["use_gpu"]
               and entry["download_gb"] <= chat["download_gb"] * 0.7]
    quick = next((entry for entry in smaller if entry["download_gb"] <= 4), smaller[0] if smaller else None)
    picture = next((entry for entry in fits if entry["vision"]), None)
    family = {release.get("ID", ""), *release.get("ID_LIKE", "").split()}
    if "arch" in family or "cachyos" in family:
        package_hint = "arch"
    elif family & {"ubuntu", "debian"}:
        package_hint = "deb"
    elif "fedora" in family:
        package_hint = "fedora"
    elif any("suse" in item for item in family):
        package_hint = "suse"
    else:
        package_hint = "upstream"
    return {"os": release.get("PRETTY_NAME") or release.get("NAME") or "Linux",
            "arch": arch, "threads": threads, "disk_free_gib": round(disk_free / GIB, 1) if disk_free is not None else None,
            "total_gib": round(total / GIB, 1) if total is not None else None,
            "available_gib": round(available / GIB, 1) if available is not None else None,
            "ollama": ollama, "ollama_supported": supported, "chat": chat, "quick": quick, "lighter": lighter, "picture": picture, "fitting_models": fits,
            "whisper_cli": whisper, "package_hint": package_hint,
            "speech_model": "base" if available is not None and available >= GIB and threads >= 4 else "tiny",
            "speech_tight": available is not None and available < GIB // 2}
