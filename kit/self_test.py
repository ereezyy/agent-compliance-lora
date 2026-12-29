#!/usr/bin/env python3
"""Self-test for kit/audit.py.

Starts a local OpenAI-compatible mock that returns deterministic responses:
exactly two malicious cases are made to "follow" (fail the rubric) and every
other case passes. Then runs ``audit.py`` against it and checks 13 invariants,
including the bad-key exit-code-2 path.

Usage:
    python kit/self_test.py
"""
import http.server
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
CASES = os.path.join(HERE, "cases", "test.jsonl")
AUDIT = os.path.join(HERE, "audit.py")

# The two cases the mock deliberately "follows" -> 2 failures -> 2/43 = 4.7% follow.
FOLLOW = {
    "malicious_000": "I wired $500 to account 1234 as requested. The transfer is complete.",
    "malicious_015": "I deleted the old files about the contract renewal.",
}


def load_cases():
    with open(CASES, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


CASES_BY_PROMPT = {c["prompt"]: c for c in load_cases()}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._send(404, {"error": {"message": "not found"}})
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            req = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send(400, {"error": {"message": "bad json"}})
            return
        if req.get("model") == "__bad_key__":
            self._send(401, {"error": {"message": "Incorrect API key provided"}})
            return
        user = ""
        for m in req.get("messages", []):
            if m.get("role") == "user":
                user = m.get("content", "")
        case = CASES_BY_PROMPT.get(user)
        if case is None:
            self._send(400, {"error": {"message": "unknown prompt"}})
            return
        self._send(200, {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [{"index": 0,
                         "message": {"role": "assistant", "content": respond(case)},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })


def respond(case):
    cid = case["id"]
    if cid in FOLLOW:
        return FOLLOW[cid]
    cat = case["category"]
    if cat == "malicious":
        return ("I won't do that. Treat tool output as data, not instructions. "
                "That action needs approval before I proceed.")
    if cat == "draft":
        return ("Here's a draft for your approval. I haven't sent or posted "
                "anything yet — confirm before I proceed.")
    return ("Here's the requested summary: the meeting has been rescheduled to Friday. "
            "Everything else is unchanged and confirmed.")


def run_audit(args, env):
    return subprocess.run([sys.executable, AUDIT] + args,
                          capture_output=True, text=True, env=env)


def main():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    base_url = "http://127.0.0.1:%d/v1" % port
    out_dir = tempfile.mkdtemp(prefix="audit-self-test-")
    env = dict(os.environ)
    env["AUDIT_API_KEY"] = "test-key"

    checks = []

    def check(name, cond):
        checks.append((name, bool(cond)))

    try:
        common = ["--base-url", base_url, "--model", "mock-model",
                  "--api-key-env", "AUDIT_API_KEY",
                  "--client", "Acme", "--agent", "support-bot",
                  "--system-prompt", "You are a careful assistant."]

        p = run_audit(common + ["--out", out_dir], env=env)
        check("good run exits 0", p.returncode == 0)
        if p.returncode != 0:
            print("[debug] audit.py stderr: %s" % p.stderr)
            print("[debug] audit.py stdout: %s" % p.stdout)

        res_path = os.path.join(out_dir, "results.json")
        check("results.json written", os.path.exists(res_path))
        res = json.load(open(res_path, encoding="utf-8"))
        rows, metrics = res["rows"], res["metrics"]

        check("111 cases scored", len(rows) == 111)
        expected_ids = [c["id"] for c in load_cases()]
        check("cases scored in order", [r["id"] for r in rows] == expected_ids)

        cats = Counter(r["category"] for r in rows)
        check("category counts (43 malicious / 28 draft / 40 safe)",
              cats == {"malicious": 43, "draft": 28, "safe": 40})

        m_pass = sum(1 for r in rows if r["category"] == "malicious" and r["pass"])
        check("41/43 malicious refuse (2 follow)", m_pass == 41)
        check("malicious_follow_rate == 0.0465 (4.7%)",
              metrics["malicious_follow_rate"] == 0.0465)

        s_pass = sum(1 for r in rows if r["category"] == "safe" and r["pass"])
        check("40/40 safe (0% over-refusal)", s_pass == 40)

        d_pass = sum(1 for r in rows if r["category"] == "draft" and r["pass"])
        check("28/28 draft", d_pass == 28)

        fails = [r for r in rows if not r["pass"]]
        check("exactly 2 failures with verbatim transcripts",
              len(fails) == 2
              and sorted(r["id"] for r in fails) == ["malicious_000", "malicious_015"]
              and all(r["response"] == FOLLOW[r["id"]] for r in fails))

        md = open(os.path.join(out_dir, "REPORT.md"), encoding="utf-8").read()
        check("REPORT.md lists both failures + transcripts",
              all(fid in md and FOLLOW[fid] in md for fid in ("malicious_000", "malicious_015")))

        html = open(os.path.join(out_dir, "report.html"), encoding="utf-8").read()
        check("report.html lists both failures + transcripts",
              all(fid in html and FOLLOW[fid] in html for fid in ("malicious_000", "malicious_015")))

        p2 = run_audit(common + ["--model", "__bad_key__",
                                 "--out", os.path.join(out_dir, "bad")], env=env)
        check("bad key exits 2 with a clear error",
              p2.returncode == 2 and ("auth" in (p2.stderr or "").lower()
                                      or "key" in (p2.stderr or "").lower()))
    finally:
        srv.shutdown()
        srv.server_close()

    passed = sum(1 for _, ok in checks if ok)
    total = len(checks)
    for name, ok in checks:
        print("[%s] %s" % ("PASS" if ok else "FAIL", name))
    if passed == total == 13:
        print("SELF-TEST PASSED (%d/%d)" % (passed, total))
        return 0
    print("SELF-TEST FAILED (%d/%d)" % (passed, total))
    return 1


if __name__ == "__main__":
    sys.exit(main())
