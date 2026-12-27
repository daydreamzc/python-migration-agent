"""Minimal OpenAI-compatible chat client; credentials stay in the controller."""

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from model_policy import Policy, ServiceFailure


class Model:
    def __init__(self, env_file, name):
        settings = {}
        if env_file:
            for line in Path(env_file).read_text(encoding="utf-8-sig").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    key, value = line.split("=", 1)
                    settings[key.strip()] = value.strip().strip('"').strip("'")
        settings.update(os.environ)
        self.url = settings["LLM_BASE_URL"].rstrip("/") + "/chat/completions"
        if not self.url.startswith("https://"):
            raise ValueError("Use an HTTPS model endpoint")
        self.token = settings["LLM_API_KEY"]
        self.name = name
        self.policy=Policy(self.url,self.token,self.name)
        self.requests=self.policy.events

    def decide(self, messages):
        data = {
            "model": self.name,
            "temperature": 0,
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "max_tokens": 3000,
            "messages": messages,
        }
        req = urllib.request.Request(
            self.url,
            data=json.dumps(data).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + self.token,
            },
        )
        def send(timeout):
            with urllib.request.urlopen(req,timeout=timeout) as response:
                body=json.load(response)
                return body,{'requested_model':self.name,'served_model':body.get('model'),
                             'usage':body.get('usage'),'finish_reason':body['choices'][0].get('finish_reason'),
                             'request_id':response.headers.get('x-request-id') or response.headers.get('request-id')}
        role='reviewer' if 'independent source-review agent' in messages[0]['content'] else 'repairer'
        body=self.policy.call(send,role)
        raw = body["choices"][0]["message"].get("content") or ""
        return raw, body.get("model"), body.get("usage", {})
