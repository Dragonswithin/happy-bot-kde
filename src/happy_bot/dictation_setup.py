"""Set up on-demand CPU dictation without a running transcription service."""
from pathlib import Path

from . import feature_runtime

PACKAGE = "pywhispercpp==1.5.1"
MODELS = {
    "tiny": (77691713, "be07e048e1e599ad46341c8d2a135645097a538221678b7acdd1b1919c6e1b21"),
    "base": (147951465, "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"),
}


def prepare(name: str, offline: bool) -> Path:
    from . import voice
    if name not in MODELS:
        raise feature_runtime.SetupError("Choose Whisper Tiny or Base.")
    target = feature_runtime.folder() / "whisper" / f"ggml-{name}.bin"
    if not voice.local_speech_engine():
        if offline:
            raise feature_runtime.SetupError("Local only is on. Enable downloads to install the speech engine.")
        feature_runtime.install_python_package(PACKAGE)
    size, digest = MODELS[name]
    if not target.is_file() or target.stat().st_size != size:
        if offline:
            raise feature_runtime.SetupError("Local only is on. Choose a model file on this computer, or enable downloads.")
        feature_runtime.download(f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{target.name}",
                                 target, size, digest)
    return target
