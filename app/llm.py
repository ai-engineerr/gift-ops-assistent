"""Thin client for the local Ollama server."""
import json
import logging
import os
import time

import httpx

log = logging.getLogger("ops.llm")

URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
MODEL = os.getenv("MODEL", "granite4.1:3b")
if ":" not in MODEL:
    MODEL += ":latest"  # the name Ollama reports
# Ollama silently truncates prompts beyond num_ctx, so set it explicitly and stay under it (see agent.fit).
NUM_CTX = 8192
MAX_OUTPUT = 700
OPTIONS = {"num_ctx": NUM_CTX, "num_predict": MAX_OUTPUT, "temperature": 0, "seed": 7}
if os.getenv("NUM_GPU"):  # NUM_GPU=0 forces CPU when developing on a machine with a GPU
    OPTIONS["num_gpu"] = int(os.environ["NUM_GPU"])


class ModelUnavailable(Exception):
    pass


class Ollama:
    def __init__(self):
        self.http = httpx.Client(base_url=URL, timeout=httpx.Timeout(300, connect=5))
        self.state = "starting"

    def chat(self, messages, tools=None):
        body = {"model": MODEL, "messages": messages, "stream": False, "think": False,
                "keep_alive": -1, "options": OPTIONS}
        if tools:
            body["tools"] = tools
        try:
            r = self.http.post("/api/chat", json=body)
        except httpx.HTTPError as e:
            raise ModelUnavailable(f"model server error: {type(e).__name__}") from e
        if r.status_code >= 500 and "tool" in r.text.lower():
            # Ollama could not parse the model's tool call. Let the agent loop correct the model.
            return {"role": "assistant", "content": "<tool_call>unparseable"}
        if r.status_code != 200:
            raise ModelUnavailable(f"model server returned {r.status_code}: {r.text[:200]}")
        d = r.json()
        log.info("prompt=%s tok (%.1fs) output=%s tok (%.1fs)", d.get("prompt_eval_count"),
                 d.get("prompt_eval_duration", 0) / 1e9, d.get("eval_count"), d.get("eval_duration", 0) / 1e9)
        return d["message"]

    def prepare(self):
        """Pull the model if it is missing, then load it into memory. Runs in a background thread."""
        while True:
            try:
                if MODEL not in self._names("/api/tags"):
                    self.state = "pulling model"
                    log.info("pulling %s ...", MODEL)
                    self._pull()
                self.state = "loading model"
                self.chat([{"role": "user", "content": "hi"}])
                self.state = "ready"
                log.info("%s is ready", MODEL)
                return
            except (httpx.HTTPError, ModelUnavailable) as e:
                self.state = f"retrying: {e}"
                log.warning("model not ready, retrying in 5 s: %s", e)
                time.sleep(5)

    def _pull(self):
        with self.http.stream("POST", "/api/pull", json={"model": MODEL}) as r:
            for line in r.iter_lines():
                d = json.loads(line)
                if "error" in d:
                    raise ModelUnavailable(d["error"])
                if d.get("total"):
                    self.state = f"pulling model: {100 * d.get('completed', 0) // d['total']}% of current layer"

    def _names(self, path):
        r = self.http.get(path, timeout=5)
        r.raise_for_status()
        return [m["name"] for m in r.json()["models"]]

    def loaded(self):
        try:
            return MODEL in self._names("/api/ps")
        except httpx.HTTPError:
            return False
