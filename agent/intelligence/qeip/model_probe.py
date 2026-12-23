"""
Model probe: one tiny generate call to measure a model's latency (4.7.3).
Run as a check job; prints one JSON line with the result.

Usage:
    python agent\\intelligence\\qeip\\model_probe.py <generate url> <model>
"""

import json
import sys
import time
import urllib.error
import urllib.request


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(json.dumps({"ok": False, "error": "usage: model_probe.py <url> <model>"}))
        return 2
    url, model = argv
    body = json.dumps({"model": model, "prompt": "Answer with the single word: ready",
                       "stream": False, "options": {"temperature": 0, "num_predict": 8}}).encode()
    started = time.time()
    try:
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "model": model, "error": str(getattr(exc, "reason", exc)),
                          "seconds": round(time.time() - started, 2)}))
        return 1
    print(f"answer: {data.get('response', '').strip()[:80]}")
    print(json.dumps({"ok": True, "model": model, "seconds": round(time.time() - started, 2),
                      "load_s": round((data.get("load_duration") or 0) / 1e9, 2),
                      "eval_tokens": data.get("eval_count"),
                      "eval_s": round((data.get("eval_duration") or 0) / 1e9, 2)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
