"""Run two local llama.cpp servers sequentially against one frozen session."""
import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from donna_replay import replay
from donna_sql import drive

MODELS = {"pocket": "pocket-mechanic-q4_k_m.gguf",
          "qwen": "Qwen2.5-1.5B-Instruct-Q4_K_M.gguf"}


@contextmanager
def server(binary, model, port):
    cmd = [str(binary), "-m", str(model), "-t", "4", "-c", "4096",
           "--host", "127.0.0.1", "--port", str(port), "--reasoning", "off"]
    proc = subprocess.Popen(cmd, start_new_session=True)
    try:
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Server exited with code {proc.returncode}")
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/health")
                if conn.getresponse().status == 200 and proc.poll() is None:
                    break
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            time.sleep(1)
        else:
            raise RuntimeError("Server did not become ready within 240 seconds")
        yield
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--db", default="donna_f150.sqlite")
    parser.add_argument("--model", choices=["both", *MODELS], default="both")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    args.experiment, args.timeout, args.thinking = "E", 600, "off"
    args.max_tokens, args.ctx, args.check = 768, 4096, False
    ai = Path.home() / "ai"
    binary = ai / "llama.cpp/build/bin/llama-server"
    names = list(MODELS) if args.model == "both" else [args.model]
    files = {name: ai / "models" / MODELS[name] for name in names}
    for file in [binary, *files.values()]:
        if not file.is_file():
            sys.exit(f"Missing {file}")
    session, rows = drive(args.db, args.session)
    paths = []
    for name, model in files.items():
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", args.port))
            except OSError as e:
                sys.exit(f"Port unavailable ({e}). Stop the old llama-server first.")
        print("Starting", model, flush=True)
        with server(binary, model, args.port):
            paths.append(replay(args, session, rows, name))
    if len(paths) == 2:
        def inputs(path):
            with path.open() as log:
                for line in log:
                    item = json.loads(line)
                    yield (item["start"], item["end"], item["system_prompt"], item["summary"])
        if list(inputs(paths[0])) != list(inputs(paths[1])):
            sys.exit("Replay inputs differ. Inspect logs before comparing.")
        print("Verified matching initial prompts and narratives for both runs.")
    print("Private results", *paths, sep="\n")


if __name__ == "__main__":
    os.umask(0o077)
    main()
