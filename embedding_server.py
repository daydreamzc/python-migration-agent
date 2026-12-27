"""CPU-only E5 embedding service. Run in an environment containing torch/transformers."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Lock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Downloaded, pinned E5 model directory")
    parser.add_argument("--model-id", default="intfloat/multilingual-e5-small")
    parser.add_argument("--port", type=int, default=8015)
    args = parser.parse_args()
    import torch
    import torch.nn.functional as functional
    from transformers import AutoModel, AutoTokenizer

    if not Path(args.model).is_dir():
        parser.error("Download the embedding model before starting this offline service")
    torch.set_num_threads(4)
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True, trust_remote_code=False)
    model = AutoModel.from_pretrained(args.model, local_files_only=True,
                                      trust_remote_code=False, use_safetensors=True).to("cpu").eval()
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != "/health":
                return self.send_json(404, {"error": "Not found"})
            self.send_json(200, {"model": args.model_id, "device": "cpu", "dimension": model.config.hidden_size})

        def do_POST(self):
            if self.path != "/v1/embeddings":
                return self.send_json(404, {"error": "Not found"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1_000_000:
                    raise ValueError("Invalid request size")
                payload = json.loads(self.rfile.read(length))
                texts = payload["input"]
                if (payload.get("model") != args.model_id or not isinstance(texts, list)
                        or not 1 <= len(texts) <= 32 or any(not isinstance(t, str) or len(t) > 16000 for t in texts)):
                    raise ValueError("Invalid model or input batch")
                if payload.get("input_type") not in ("query", "document"):
                    raise ValueError("input_type must be query or document")
                prefix = "query: " if payload["input_type"] == "query" else "passage: "
                with lock, torch.inference_mode():
                    batch = tokenizer([prefix + text for text in texts], padding=True, truncation=True,
                                      max_length=512, return_tensors="pt")
                    output = model(**batch).last_hidden_state
                    mask = batch["attention_mask"].unsqueeze(-1).bool()
                    pooled = output.masked_fill(~mask, 0.0).sum(1) / mask.sum(1).clamp(min=1)
                    vectors = functional.normalize(pooled, p=2, dim=1).tolist()
                self.send_json(200, {"model": args.model_id,
                                     "data": [{"index": i, "embedding": vector} for i, vector in enumerate(vectors)]})
            except (ValueError, KeyError, TypeError) as exc:
                self.send_json(400, {"error": str(exc)})
            except Exception:
                self.send_json(500, {"error": "Embedding execution failed"})

        def log_message(self, format, *values):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Embedding service ready at http://127.0.0.1:{args.port} ({args.model_id}, CPU)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
