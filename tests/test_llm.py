import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from inboxwatch import llm
from inboxwatch.llm import LocalModel
from inboxwatch.models import ModelUnavailable

NPU = "qwen2.5-coder-7b-instruct-qnn-npu:1"
CPU = "qwen2.5-coder-7b-instruct-generic-cpu:4"
GOOD = '{"a": 1}'


class Machine:
    """A fake Foundry install: HTTP server, files, processes and command line."""

    def __init__(self, root):
        self.root, self.replies, self.requests, self.commands = root, [], [], []
        self.images = {100: llm.DAEMON}      # pid -> image name
        self.next_pid, self.hanging = 101, set()
        self.start_works = True
        machine = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):     # the catalog, whose first hit is a model that is not installed
                self.answer(200, json.dumps({"data": [{"id": CPU}, {"id": NPU}]}))

            def do_POST(self):
                machine.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                reply = machine.replies.pop(0)
                if reply == "hang":
                    time.sleep(0.4)
                elif isinstance(reply, int):
                    self.answer(reply, "{}")
                else:
                    self.answer(200, json.dumps({"choices": [{"message": {"content": reply}}]}))

            def answer(self, status, text):
                self.send_response(status)
                self.send_header("Content-Length", str(len(text.encode())))
                self.end_headers()
                self.wfile.write(text.encode())

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.install(NPU)
        self.write_daemon(100)

    def install(self, name):
        folder = self.root / "cache" / "models" / "Microsoft" / name.replace(":", "-") / "v1"
        folder.mkdir(parents=True)
        (folder / "inference_model.json").write_text(json.dumps({"Name": name}))

    def write_daemon(self, pid, url=None):
        url = url or f"http://127.0.0.1:{self.server.server_port}"
        (self.root / "daemon.json").write_text(json.dumps({"pid": pid, "web_urls": [url]}))

    def run(self, command, timeout, creationflags, **kwargs):
        command = list(command)
        assert creationflags == llm._NO_WINDOW
        if command[0] == "tasklist":
            pid = int(command[2].split()[-1])
            row = f'"{self.images[pid]}","{pid}","Console","1","9 K"' if pid in self.images else "INFO: No tasks"
            return SimpleNamespace(stdout=row + "\n")
        self.commands.append(" ".join(command))
        if command[1:3] == ["server", "stop"] and "stop" not in self.hanging:
            self.images = {p: i for p, i in self.images.items() if i != llm.DAEMON}
        if command[0] == "taskkill":
            del self.images[int(command[-1])]
        if command[1:3] == ["server", "start"] and self.start_works:
            self.images[self.next_pid] = llm.DAEMON
            self.write_daemon(self.next_pid)
            self.next_pid += 1
        if command[2] in self.hanging:
            raise subprocess.TimeoutExpired(command, timeout)
        return SimpleNamespace(returncode=0)

    def model(self, **kwargs):
        return LocalModel(foundry_dir=self.root, request_timeout=0.15, **kwargs)


LOAD = f"foundry model load {NPU}"
RECOVERY = ["foundry server stop", "foundry server start", LOAD]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    fake = Machine(tmp_path)
    monkeypatch.setattr(subprocess, "run", fake.run)
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def ask(model):
    return model.chat_json("system", "user")


@pytest.mark.parametrize("reply", [GOOD, f"```json\n{GOOD}\n```", f"Sure {{here}}:\n{GOOD} Hope it helps {{}}"])
def test_extracts_json(machine, reply):
    machine.replies = [reply]
    assert ask(machine.model()) == {"a": 1}


def test_loads_once_and_uses_installed_model_not_first_catalog_hit(machine):
    machine.replies = [GOOD, GOOD]
    model = machine.model()
    ask(model), ask(model)
    assert [r["model"] for r in machine.requests] == [NPU, NPU]
    assert machine.commands == [LOAD]


def test_prefers_npu_when_several_are_installed(machine):
    machine.install(CPU)
    assert machine.model().model_id() == NPU


def test_no_matching_install(machine):
    with pytest.raises(ModelUnavailable, match="no installed model"):
        ask(machine.model(model_prefix="phi"))
    assert machine.commands == []


def test_invalid_json_is_retried_once(machine):
    machine.replies = ["nope", GOOD]
    assert ask(machine.model()) == {"a": 1}
    machine.replies = ["nope", "[1]"]
    with pytest.raises(ValueError):
        ask(machine.model())
    assert len(machine.requests) == 4


@pytest.mark.parametrize("failure", ["hang", 500])
def test_crash_then_recovery_when_stop_works(machine, failure):
    machine.replies = [failure, GOOD]
    assert ask(machine.model()) == {"a": 1}
    assert machine.commands == [LOAD, *RECOVERY]


def test_stop_hangs_so_that_one_pid_is_ended(machine):
    machine.hanging.add("stop")
    machine.images[55] = llm.DAEMON     # some other instance, never touched
    machine.replies = [500, GOOD]
    assert ask(machine.model()) == {"a": 1}
    assert machine.commands == [LOAD, "foundry server stop", "taskkill /F /PID 100", "foundry server start", LOAD]
    assert 55 in machine.images


@pytest.mark.parametrize("image", ["notepad.exe", "foundrylocald.exe.bak", "xfoundrylocald.exe"])
def test_pid_of_another_program_is_not_ended(machine, monkeypatch, image):
    def run(command, **kwargs):
        if list(command[1:3]) == ["server", "stop"]:
            machine.images[100] = image     # the service exits and its pid is reused
            machine.commands.append("foundry server stop")
            return SimpleNamespace(returncode=0)
        return machine.run(command, **kwargs)
    monkeypatch.setattr(subprocess, "run", run)
    machine.replies = [500, GOOD]
    assert ask(machine.model()) == {"a": 1}
    assert not any("taskkill" in c for c in machine.commands)
    assert machine.images[100] == image


def test_crash_twice_restarts_only_once_per_instance(machine):
    machine.replies = [500, 500, 500]
    model = machine.model()
    for _ in range(2):
        with pytest.raises(ModelUnavailable):
            ask(model)
    assert machine.commands == [LOAD, *RECOVERY]


def test_restart_not_allowed(machine):
    machine.replies = [500]
    with pytest.raises(ModelUnavailable, match="HTTP 500"):
        ask(machine.model(allow_restart=False))
    assert machine.commands == [LOAD]


@pytest.mark.parametrize("stale", ["gone", "reused", "no file"])
def test_service_down_is_started_even_when_restart_is_not_allowed(machine, stale):
    machine.images = {100: "other.exe"} if stale == "reused" else {}
    if stale == "no file":
        (machine.root / "daemon.json").unlink()
    machine.replies = [GOOD]
    assert ask(machine.model(allow_restart=False)) == {"a": 1}
    assert machine.commands == ["foundry server start", LOAD]


def test_service_never_starts(machine):
    machine.images, machine.start_works = {}, False
    with pytest.raises(ModelUnavailable, match="not running"):
        ask(machine.model())
    assert machine.commands == ["foundry server start", "foundry server stop", "foundry server start"]


def test_load_hangs(machine):
    machine.hanging.add("load")
    with pytest.raises(ModelUnavailable, match="loading"):
        ask(machine.model())
    assert machine.commands == [LOAD, *RECOVERY]


def test_refused_request_does_not_restart(machine):
    machine.replies = [400]
    with pytest.raises(ModelUnavailable, match="400"):
        ask(machine.model())
    assert machine.commands == [LOAD]


@pytest.mark.parametrize("url", ["http://192.168.1.5:80", "http://example.com:80", "https://127.0.0.1:1",
                                 "http://127.0.0.1.example.com:80", "http://127.0.0.1@example.com:80"])
def test_only_loopback(machine, url):
    machine.write_daemon(100, url)
    with pytest.raises(ModelUnavailable, match="not on this computer"):
        ask(machine.model())
    assert machine.commands == machine.requests == []


def test_foundry_missing(machine, monkeypatch):
    def run(command, **kwargs):
        if command[0] == "foundry":
            raise FileNotFoundError
        return machine.run(command, **kwargs)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ModelUnavailable, match="could not run foundry"):
        ask(machine.model())
