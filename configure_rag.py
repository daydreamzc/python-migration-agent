"""Create a local CPU embedding runtime profile without storing credentials."""

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--model-path", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8015)
    args = parser.parse_args()
    if not args.python.is_file() or not (args.model_path / "model.safetensors").is_file():
        parser.error("Provide an existing Python interpreter and downloaded model")
    manifest = json.loads((args.model_path / "download-manifest.json").read_text(encoding="utf-8"))
    runtime = {"python": str(args.python.resolve()), "model_dir": str(args.model_path.resolve()),
               "model_id": manifest["repository"] + "@" + manifest["revision"], "port": args.port}
    target = Path(__file__).with_name("rag_runtime.json")
    target.write_text(json.dumps(runtime, indent=2), encoding="utf-8")
    print(str(target))


if __name__ == "__main__":
    main()
