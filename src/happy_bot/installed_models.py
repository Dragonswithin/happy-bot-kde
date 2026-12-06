"""Inventory local chat downloads independently of the recommendations for this computer."""

import hashlib
import json
from urllib.parse import urlsplit
from urllib.request import Request

from . import local_chat, model_discovery
from .feature_runtime import SetupError
from .network import is_local_address, urlopen


def _managed(store):
    manifests = store / "manifests"
    for path in sorted(manifests.glob("*/*/*/*")):
        registry, namespace, family, tag = path.relative_to(manifests).parts
        try:
            raw = path.read_bytes()
            manifest = json.loads(raw)
            if not isinstance(manifest, dict) or not manifest.get("layers"):
                continue
            size = sum(blob["size"] for blob in [manifest["config"], *manifest["layers"]])
        except (ValueError, TypeError, KeyError, OSError):
            continue
        name = f"{family}:{tag}"
        if namespace != "library" or registry != "registry.ollama.ai":
            name = f"{namespace}/{name}"
        if registry != "registry.ollama.ai":
            name = f"{registry}/{name}"
        # Ollama may wrap the original distribution manifest in a layer and report
        # that layer's digest in /api/tags. Keep the on-disk hash for the confirmation.
        original = next((layer.get("digest", "").removeprefix("sha256:") for layer in manifest["layers"]
                         if layer.get("mediaType") == "application/vnd.docker.distribution.manifest.v2+json"), "")
        yield dict(model=name, source="managed", size=size, digest=hashlib.sha256(raw).hexdigest(),
                   original_digest=original, deletable=True)


def _at_engine(endpoint):
    with urlopen(endpoint + "/api/tags", timeout=2) as response:
        entries = json.load(response)["models"]
    if not isinstance(entries, list):
        raise ValueError("The service did not return an installed model list.")
    return [dict(model=item["name"], source=endpoint, size=item.get("size", 0),
                 digest=item["digest"].removeprefix("sha256:"), deletable=True)
            for item in entries if isinstance(item, dict) and isinstance(item.get("name"), str)
            and isinstance(item.get("digest"), str)]


def _same_service(url, endpoint):
    if not endpoint or not is_local_address(url):
        return False
    a, b = urlsplit(url), urlsplit(endpoint)
    return a.scheme == b.scheme and a.port == b.port and (
        a.hostname == b.hostname or {a.hostname, b.hostname} <= {"localhost", "127.0.0.1"})


def _aliases(settings, endpoint, model):
    return [name for name, entry in settings["models"].items() if _same_service(entry["base_url"], endpoint)
            and (entry["model"] == model or entry["model"] + ":latest" == model)]


def inventory(server):
    managed = local_chat.endpoint(server.unit_dir)
    rows = list(_managed(local_chat.root(server.settings) / "models"))
    for service in model_discovery.discover_local(skip_ports=(server.state.port,)):
        url = urlsplit(service["base_url"])
        endpoint = f"{url.scheme}://{url.netloc}"
        if _same_service(endpoint, managed):
            continue
        try:
            rows.extend(_at_engine(endpoint))
        except (ValueError, TypeError, KeyError, OSError):
            loaded = ({item["id"] for item in service["models"] if item["loaded"]} if service["loaded_known"]
                      else model_discovery.loaded_model_names(endpoint) or set())
            rows.extend(dict(model=item["id"], source=endpoint, size=0, deletable=False)
                        for item in service["models"] if item["id"] in loaded)
    for row in rows:
        aliases = _aliases(server.settings, managed if row["source"] == "managed" else row["source"], row["model"])
        row["configured"] = bool(aliases)
        row["router"] = any(server.settings["models"][name].get("chat_router") for name in aliases)
    return rows


def delete(server, body):
    source, model, digest = (body.get(key) for key in ("source", "model", "digest"))
    managed = source == "managed"
    endpoint = local_chat.endpoint(server.unit_dir) if managed else source
    if not model or not digest or (not managed and not is_local_address(endpoint)):
        raise SetupError("The installed model service is unavailable. Refresh the list.")
    if not managed and endpoint not in {f"http://{host}:{urlsplit(endpoint).port}" for host in ("127.0.0.1", "[::1]")}:
        raise SetupError("Choose a model from a local service.")
    with server.download_storage.lock, server.local_chat_setup.lock:
        if (server.local_chat_setup.status()["state"] == "working" or server.download_storage.running
                or server.engine_tuning.status()["state"] == "working" or server.conversations.busy()):
            raise SetupError("Wait for the current chat, setup, or folder move to finish, then try again.")
        engine_digests = {digest}
        started = False
        try:
            if managed:
                location = local_chat.root(server.settings)
                current = next((row for row in _managed(location / "models") if row["model"] == model), None)
                if not current or current["digest"] != digest:
                    raise SetupError("This download has changed or was already removed. Refresh the list.")
                if current["original_digest"]:
                    engine_digests.add(current["original_digest"])
                if not endpoint or not local_chat.answering(endpoint, 0.2):
                    if not server.manage_units:
                        raise SetupError("The local engine is unavailable.")
                    if not endpoint:
                        binary = local_chat.existing_binary(False, location) or local_chat.existing_binary(True, location)
                        if not binary:
                            raise SetupError("The local engine is missing. Restore it before deleting this download.")
                        endpoint = local_chat.engine_service(server.unit_dir, binary, location)
                        started = True
                    else:
                        active, _ = local_chat.user_timers.systemctl("is-active", local_chat.UNIT)
                        local_chat._systemctl("start", local_chat.UNIT)
                        started = not active
                        if not local_chat.answering(endpoint, 10):
                            raise SetupError("The local engine could not start to delete this model.")
            if not any(item["model"] == model and item["digest"] in engine_digests for item in _at_engine(endpoint)):
                raise SetupError("This download has changed or was already removed. Refresh the list.")
            request = Request(endpoint + "/api/delete", method="DELETE", headers={"Content-Type": "application/json"},
                              data=json.dumps({"model": model}).encode())
            with urlopen(request, timeout=30):
                pass
        finally:
            if started:
                local_chat._systemctl("stop", local_chat.UNIT)

        def forget(settings):
            for name in _aliases(settings, endpoint, model):
                del settings["models"][name]
            order = [name for name in settings["model_order"] if name in settings["models"]]
            settings.update(model_order=order, active_model=order[0] if order else "")

        server.mutate_settings(forget)
    return {"ok": True, "chat_ready": bool(server.settings["models"])}
