"""Client for the Foundry Local model on this machine. Only ever talks to a loopback address."""
from __future__ import annotations

import csv
import http.client
import ipaddress
import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from .models import ModelUnavailable

DAEMON = "foundrylocald.exe"


class _Down(Exception):
    """The service is not running."""


class _Broken(Exception):
    """The service is running but hangs or fails, as it does after an NPU crash."""


class LocalModel:
    def __init__(self, model_prefix="qwen2.5-coder-7b", allow_restart=True, *, foundry_dir=None,
                 request_timeout=60, load_timeout=300, server_timeout=60, stop_timeout=40):
        self.model_prefix = model_prefix
        self.allow_restart = allow_restart
        self.foundry_dir = Path(foundry_dir) if foundry_dir else Path.home() / ".foundry"
        self.request_timeout = request_timeout
        self.load_timeout = load_timeout      # a cold load takes about 3 minutes
        self.server_timeout = server_timeout
        self.stop_timeout = stop_timeout
        self._warmed = self._started = self._restarted = False

    def chat_json(self, system: str, user: str, max_tokens: int = 250) -> dict:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        for _ in range(2):
            found = _find_object(self._complete(messages, max_tokens))
            if found is not None:
                return found
            # At temperature 0 an identical request would give the identical bad answer.
            messages = [messages[0], {"role": "user", "content": user + "\n\nReply with one valid JSON object only."}]
        raise ValueError("the model did not return a JSON object")

    def model_id(self) -> str:
        """The installed id matching the prefix. /v1/models is not used: it lists the whole catalog."""
        found = []
        for path in (self.foundry_dir / "cache" / "models").glob("*/*/*/inference_model.json"):
            try:
                name = json.loads(path.read_text("utf-8-sig"))["Name"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if isinstance(name, str) and name.startswith(self.model_prefix):
                found.append(name)
        if not found:
            raise ModelUnavailable(f"no installed model matches {self.model_prefix!r}")
        # Prefer the NPU build, then the highest version.
        return max(found, key=lambda n: ("npu" in n, _version(n), n))

    def _complete(self, messages, max_tokens) -> str:
        model = self.model_id()
        body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": 0, "stream": False}
        while True:   # ends: starting and restarting can each happen only once per instance
            try:
                if not self._warmed:
                    # Loading first keeps a cold load from looking like a hung request.
                    self._address()
                    if not self._run("foundry", "model", "load", model, timeout=self.load_timeout):
                        raise _Broken("loading the model timed out")
                    self._warmed = True
                return self._request(body)
            except _Down as error:
                if not self._started:
                    self._start()
                    continue
                problem = error
            except _Broken as error:
                problem = error
            if not self.allow_restart or self._restarted:
                raise ModelUnavailable(f"the local model is not responding ({problem})")
            self._restarted = True
            self._stop()
            self._start()

    def _start(self):
        self._started, self._warmed = True, False
        self._run("foundry", "server", "start", timeout=self.server_timeout)

    def _stop(self):
        """After an NPU crash `server stop` and `server restart` can fail, leaving the old process behind."""
        pid = self._daemon_info().get("pid")
        self._run("foundry", "server", "stop", timeout=self.stop_timeout)
        if _is_daemon(pid):
            self._run("taskkill", "/F", "/PID", str(pid), timeout=15)

    def _run(self, *command, timeout) -> bool:
        """False on timeout. Exit codes are ignored because the next request shows whether it worked."""
        try:
            # No pipes: the background service would inherit them and keep this call waiting.
            subprocess.run(command, timeout=timeout, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
            return True
        except subprocess.TimeoutExpired:
            return False
        except OSError as error:
            raise ModelUnavailable(f"could not run {command[0]} ({type(error).__name__})") from None

    def _daemon_info(self) -> dict:
        try:
            info = json.loads((self.foundry_dir / "daemon.json").read_text("utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return info if isinstance(info, dict) else {}

    def _address(self) -> tuple[str, int]:
        """Read every time, because the port changes when the service restarts."""
        info = self._daemon_info()
        # The file outlives the process, and another program could be using the old port by now.
        if not _is_daemon(info.get("pid")):
            raise _Down("the service is not running")
        try:
            parts = urlsplit(info["web_urls"][0])
            scheme, host, port = parts.scheme, parts.hostname, parts.port
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise _Broken("no service address") from None
        try:
            loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if scheme != "http" or not loopback or not port:
            raise ModelUnavailable("the model service address is not on this computer")
        return host, port

    def _request(self, body) -> str:
        host, port = self._address()
        # http.client ignores proxy settings and never follows redirects, so mail text stays on this machine.
        connection = http.client.HTTPConnection(host, port, timeout=self.request_timeout)
        try:
            connection.request("POST", "/v1/chat/completions", json.dumps(body).encode(),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            data = response.read()
        except (OSError, http.client.HTTPException) as error:
            raise _Broken(type(error).__name__) from None
        finally:
            connection.close()
        if response.status >= 500:
            raise _Broken(f"HTTP {response.status}")
        if response.status != 200:
            raise ModelUnavailable(f"the model service refused the request (HTTP {response.status})")
        try:
            return str(json.loads(data)["choices"][0]["message"]["content"])
        except (ValueError, KeyError, IndexError, TypeError):
            return ""


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _is_daemon(pid) -> bool:
    """True only when this exact pid is alive and is the Foundry service."""
    if type(pid) is not int or pid <= 0:
        return False
    try:
        listing = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=15,
                                 capture_output=True, text=True, errors="replace", creationflags=_NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(row[:2] == [DAEMON, str(pid)] for row in csv.reader(listing.splitlines()))


def _version(name: str) -> int:
    tail = name.rpartition(":")[2]
    return int(tail) if tail.isdigit() else 0


def _find_object(text: str) -> dict | None:
    """The first JSON object in the text, ignoring code fences and prose around it."""
    decoder = json.JSONDecoder()
    at = text.find("{")
    while at != -1:
        try:
            return decoder.raw_decode(text, at)[0]
        except (ValueError, RecursionError):
            at = text.find("{", at + 1)
    return None
