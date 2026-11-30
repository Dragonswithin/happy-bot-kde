"""Small English CPU sentence embeddings from pinned Model2Vec Potion weights."""

from . import feature_runtime

# Upstream safetensors and WordPiece vocabulary. No publisher code is executed.
MODELS = {
    "potion-base-2M": (
        "389b9f64be5aa4ae7a6bc6fe95ef20ce485ae5da",
        7559256,
        "f95ffde02ad06f63ae38eb9d400038cd5ccaf8411ec3cb650c6025113f96cbb8",
        64,
    ),
    "potion-base-8M": (
        "bf8b056651a2c21b8d2565580b8569da283cab23",
        30236760,
        "f65d0f325faadc1e121c319e2faa41170d3fa07d8c89abd48ca5358d9a223de2",
        256,
    ),
}
TOKENIZER = ("tokenizer.json", 683666, "e67e803f624fb4d67dea1c730d06e1067e1b14d830e2c2202569e3ef0f70bb50")


PACKAGE = "model2vec==0.11.0"
CONFIG_DIGEST = {
    "potion-base-2M": "b2a89173391ca774c2d7323090a993a9a1553faa5b40eb37bb7cec6685fbea47",
    "potion-base-8M": "2a6ac0e9aaa356a68a5688070db78fc3a464fefe85d2f06a1905ce3718687553",
}


def model_dir(model):
    return feature_runtime.folder() / "file-embeddings" / model


def prepare(model, offline, progress):
    rev, size, digest, _ = MODELS[model]
    config = ("config.json", 200 if model == "potion-base-2M" else 202, CONFIG_DIGEST[model])
    for name, length, sha in (TOKENIZER, config, ("model.safetensors", size, digest)):
        target = model_dir(model) / name
        if target.is_file() and target.stat().st_size == length:
            continue
        if offline():
            raise ValueError(
                "The file search model needs a download. Allow downloads in Privacy or choose an installed model."
            )
        url = f"https://huggingface.co/minishlab/{model}/resolve/{rev}/{name}"
        feature_runtime.download(url, target, length, sha, progress=progress)
