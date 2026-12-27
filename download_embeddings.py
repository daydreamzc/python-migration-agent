"""Download only a public E5 encoder and tokenizer, pinned to its resolved revision."""

import argparse
import hashlib
import json
from pathlib import Path
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--source", choices=["huggingface", "modelscope"], default="huggingface")
    args = parser.parse_args()
    if args.source == "modelscope":
        # Tokenizer/config files must already come from the pinned Hugging Face snapshot.
        metadata = args.destination / ".cache" / "huggingface" / "download" / "config.json.metadata"
        revision = metadata.read_text().splitlines()[0]
        expected = "1a55775f53449dac10a2bcbc312469fac40b96d53198c407081a831f81c98477"
        url = "https://modelscope.cn/models/intfloat/multilingual-e5-small/resolve/master/model.safetensors"
        partial = args.destination / "model.safetensors.part"
        digest = hashlib.sha256()
        with urllib.request.urlopen(url, timeout=45) as response, partial.open("wb") as output:
            while chunk := response.read(4 * 1024 * 1024):
                output.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError("Mirror weights do not match the original published SHA-256")
        partial.replace(args.destination / "model.safetensors")
        record = {"repository": "intfloat/multilingual-e5-small", "revision": revision,
                  "directory": str(args.destination), "weights_source": url, "weights_sha256": expected}
        (args.destination / "download-manifest.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        print(json.dumps(record), flush=True)
        return
    from huggingface_hub import HfApi, snapshot_download
    repository = "intfloat/multilingual-e5-small"
    revision = HfApi(token=False).model_info(repository).sha
    folder = snapshot_download(
        repository, revision=revision, local_dir=str(args.destination), token=False,
        allow_patterns=["config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
                        "special_tokens_map.json", "sentencepiece.bpe.model", "README.md"],
    )
    record = {"repository": repository, "revision": revision, "directory": folder}
    (args.destination / "download-manifest.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps(record), flush=True)


if __name__ == "__main__":
    main()
