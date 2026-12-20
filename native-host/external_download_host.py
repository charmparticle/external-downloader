#!/usr/bin/env python3
"""Native messaging host for the External Downloader Firefox extension.

Reads one JSON message from Firefox (4-byte little-endian length prefix),
hands the download to the chosen engine, and streams status messages back
(started -> progress... -> done). One process per download; a
{"action": "cancel"} message stops it.

Engines: curl, wget, aria2c (run as child processes, with progress) and
JDownloader (sent to the running app over Click'n'Load; no progress).

Security notes:
  * Programs are run with an argument list, never through a shell.
  * URL, cookies, referrer and user agent never go on the command line:
    curl and aria2c read them from stdin, wget from a private temp config
    file, so cookies don't show up in the process list.
  * The output filename is reduced to a bare, sanitized basename and the final
    path is confirmed to sit inside the chosen folder.
"""
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

IS_WIN = os.name == "nt"
PROGRESS_INTERVAL = 0.4  # seconds between progress messages
ENGINES = ("curl", "wget", "aria2c", "jdownloader")
_send_lock = threading.Lock()


# ---------------------------------------------------------------- messaging

def read_message():
    raw_len = sys.stdin.buffer.read(4)
    if len(raw_len) < 4:
        return None
    (length,) = struct.unpack("<I", raw_len)
    return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))


def send(obj):
    data = json.dumps(obj).encode("utf-8")
    with _send_lock:  # progress and done messages come from different threads
        sys.stdout.buffer.write(struct.pack("<I", len(data)))
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


# ---------------------------------------------------------------- helpers

_UNITS = {
    "": 1, "B": 1,
    "k": 1024, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5,
    "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4,
}


def parse_size(token):
    m = re.match(r"^([\d.]+)([kKMGTP]?(?:iB)?|B)?$", token or "")
    if not m or m.group(1) == ".":
        return None
    return int(float(m.group(1)) * _UNITS.get(m.group(2) or "", 1))


def _popen_flags():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}


_CANDIDATES = {
    "curl": [r"C:\Windows\System32\curl.exe"] if IS_WIN else
            ["/usr/bin/curl", "/opt/homebrew/bin/curl", "/usr/local/bin/curl"],
    "wget": [] if IS_WIN else
            ["/usr/bin/wget", "/opt/homebrew/bin/wget", "/usr/local/bin/wget"],
    "aria2c": [] if IS_WIN else
              ["/usr/bin/aria2c", "/opt/homebrew/bin/aria2c", "/usr/local/bin/aria2c"],
}


def find_tool(name, required=True):
    found = shutil.which(name)
    if found:
        return found
    # Firefox launched from the Dock/Start menu may have a minimal PATH.
    for c in _CANDIDATES.get(name, []):
        if os.path.isfile(c):
            return c
    if required:
        raise RuntimeError(f"{name} not found on this system")
    return None


def tool_version(path):
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True,
                             timeout=5, **_popen_flags()).stdout
        return (out.splitlines() or [""])[0].strip()
    except Exception as e:
        return f"(found, but --version failed: {e})"


def resolve_folder(folder):
    folder = (folder or "").strip() or os.path.join("~", "Downloads")
    folder = os.path.abspath(os.path.expandvars(os.path.expanduser(folder)))
    os.makedirs(folder, exist_ok=True)
    return folder


_BAD_CHARS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


def safe_name(name):
    name = os.path.basename((name or "").replace("\\", "/"))
    name = _BAD_CHARS.sub("_", name).strip(" .")
    return name[:200]


def unique_path(folder, name):
    base, ext = os.path.splitext(name)
    path = os.path.join(folder, name)
    n = 1
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}){ext}")
        n += 1
    return path


def one_line(value):
    return str(value).replace("\r", "").replace("\n", "")


def cfg_quote(value):
    value = one_line(value)
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def split_extra(extra):
    extra = (extra or "").strip()
    return shlex.split(extra, posix=not IS_WIN) if extra else []


# ---------------------------------------------------------------- progress parsers
# Each parser gets one output line at a time and returns a progress dict, or
# None for lines that aren't progress (those are kept for error messages).

class CurlParser:
    path = None

    def feed(self, line):
        """curl's default progress meter (12 columns):
        %Total Total %Recv Received %Xferd Xferd Dload Upload TimeTotal TimeSpent TimeLeft Speed
        """
        t = line.split()
        if len(t) != 12 or not t[0].isdigit() or not t[2].isdigit():
            return None
        total, received, speed = parse_size(t[1]), parse_size(t[3]), parse_size(t[11])
        if total is None or received is None:
            return None
        return {
            "total": total,
            "received": received,
            "percent": int(t[2]) if total else None,
            "speed": speed or 0,
            "eta": None if t[10].startswith("-") else t[10],
        }

    def is_noise(self, line):
        return line.lstrip().startswith(("% Total", "Dload"))


class WgetParser:
    """wget --progress=dot (1 KiB per dot, 50 KiB per line), run with LC_ALL=C:
         Length: 3145728 (3.0M) [application/octet-stream]
         Saving to: '/path/file.bin'
              0K .......... .......... ..........  1% 1.48M 2s
    """
    _DOTS = re.compile(r"^\s*(\d+)K\s([ .]+)(.*)$")

    def __init__(self):
        self.total = 0
        self.path = None

    def feed(self, line):
        m = re.match(r"^Length:\s+(\d+)", line)
        if m:
            self.total = int(m.group(1))
            return None
        m = re.match(r"^Saving to:\s+['‘\"](.+)['’\"]\s*$", line)
        if m:
            self.path = m.group(1)
            return None
        m = self._DOTS.match(line)
        if not m:
            return None
        received = (int(m.group(1)) + m.group(2).count(".")) * 1024
        rest = m.group(3).split()
        percent = None
        if rest and rest[0].endswith("%"):
            percent = int(rest.pop(0)[:-1])
            if self.total:
                received = self.total * percent // 100
        speed = parse_size(rest[0]) if rest else 0
        eta = rest[1] if len(rest) > 1 and not rest[1].startswith("=") else None
        if len(rest) > 1 and rest[1].startswith("="):  # final line: "=2.4s" is total time
            received = self.total or received
        return {"total": self.total, "received": min(received, self.total or received),
                "percent": percent, "speed": speed or 0, "eta": eta}

    def is_noise(self, line):
        return False


class Aria2Parser:
    """aria2c console readout, printed once per --summary-interval:
         [#08bae4 1.2MiB/3.0MiB(41%) CN:1 DL:1.3MiB ETA:1s]
         FILE: /path/file.bin
       and the final results table:
         08bae4|OK  |   1.2MiB/s|/path/file.bin
    """
    _READOUT = re.compile(
        r"^\[#\w+\s+([\d.]+\w*)(?:/([\d.]+\w*)\((\d+)%\))?.*?(?:DL:([\d.]+\w*))?(?:\s+ETA:(\w+))?\]$")

    def __init__(self):
        self.path = None
        self.result_ok = None

    def feed(self, line):
        line = line.strip()
        if line.startswith("FILE: "):
            self.path = line[6:].strip()
            return None
        m = re.match(r"^[0-9a-f]+\|(\w+)\s*\|[^|]*\|(.+)$", line)
        if m:
            self.result_ok = m.group(1) == "OK"
            if self.result_ok:
                self.path = m.group(2).strip()
            return None
        m = self._READOUT.match(line)
        if not m:
            return None
        received, total = parse_size(m.group(1)) or 0, parse_size(m.group(2)) or 0
        return {"total": total, "received": received,
                "percent": int(m.group(3)) if m.group(3) else None,
                "speed": parse_size(m.group(4)) or 0, "eta": m.group(5)}

    def is_noise(self, line):
        s = line.strip()
        return (not s or s.startswith(("***", "===", "---", "Download Results", "gid ",
                                       "Status Legend", "(OK)", "(ERR)", "(INPR)", "(RM)"))
                or "resume download" in s or "see the log file" in s)


# ---------------------------------------------------------------- process runner

def pump(stream, parser, log):
    """Read a child's output, turning progress lines into progress messages and
    keeping everything else in `log`."""
    buf = b""
    last_sent = 0.0
    pending = None
    while True:
        chunk = stream.read1(4096)
        if not chunk:
            break
        buf += chunk
        *lines, buf = re.split(rb"[\r\n]", buf)
        for raw in lines:
            line = raw.decode("utf-8", "replace")
            if not line.strip():
                continue
            prog = parser.feed(line)
            if prog:
                pending = prog
            elif not parser.is_noise(line):
                log.append(line.strip())
        now = time.monotonic()
        if pending and now - last_sent >= PROGRESS_INTERVAL:
            send({"type": "progress", **pending})
            last_sent, pending = now, None
    if buf.strip():
        line = buf.decode("utf-8", "replace")
        if not parser.feed(line) and not parser.is_noise(line):
            log.append(line.strip())
    if pending:
        send({"type": "progress", **pending})


def watch_stdin(proc, state):
    """Listen for a cancel request from the extension while the engine runs."""
    while True:
        try:
            msg = read_message()
        except Exception:
            return
        if msg is None:
            return
        if msg.get("action") == "cancel" and proc.poll() is None:
            state["cancelled"] = True
            proc.terminate()


def run_engine(args, stdin_text, parser, progress_on_stderr=True, env=None):
    """Run a download program. Progress is read from stderr (curl, wget) or
    from stdout with stderr merged in (aria2c). Returns (code, cancelled, log, stdout)."""
    proc = subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if progress_on_stderr else subprocess.STDOUT,
        env=env,
        **_popen_flags(),
    )
    proc.stdin.write(stdin_text.encode("utf-8"))
    proc.stdin.close()

    log, state = [], {"cancelled": False}
    progress_stream = proc.stderr if progress_on_stderr else proc.stdout
    t = threading.Thread(target=pump, args=(progress_stream, parser, log), daemon=True)
    t.start()
    threading.Thread(target=watch_stdin, args=(proc, state), daemon=True).start()

    stdout = proc.stdout.read() if progress_on_stderr else b""
    proc.wait()
    t.join(timeout=5)
    return proc.returncode, state["cancelled"], log, stdout.decode("utf-8", "replace").strip()


def remove_quietly(*paths):
    for p in paths:
        if p and os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass


def finish(ok, cancelled, code, path, error):
    send({
        "type": "done",
        "ok": ok,
        "cancelled": cancelled,
        "code": code,
        "path": path or "",
        "error": "Cancelled" if cancelled else "" if ok else (error or "")[-500:],
    })


# ---------------------------------------------------------------- engines

def download_curl(msg, folder, out_path):
    args = [
        find_tool("curl"),
        "--location", "--fail", "--show-error",  # progress meter stays on
        "--retry", "3", "--retry-delay", "2",
        "--remote-time",
        "--write-out", "%{filename_effective}",
    ]
    if out_path:
        args += ["--output", out_path]
    else:
        # Let curl pick the name from Content-Disposition or the URL.
        args += ["--output-dir", folder, "--remote-name", "--remote-header-name"]
    args += split_extra(msg.get("extraArgs"))
    args += ["--config", "-"]

    cfg = [f"url = {cfg_quote(msg['url'])}"]
    if msg.get("referrer"):
        cfg.append(f"referer = {cfg_quote(msg['referrer'])}")
    if msg.get("userAgent"):
        cfg.append(f"user-agent = {cfg_quote(msg['userAgent'])}")
    if msg.get("cookie"):
        cfg.append(f"header = {cfg_quote('Cookie: ' + msg['cookie'])}")

    parser = CurlParser()
    code, cancelled, log, stdout = run_engine(args, "\n".join(cfg) + "\n", parser)
    ok = code == 0 and not cancelled
    if not ok:
        remove_quietly(out_path)  # don't leave a partial/error-page file behind
    path = os.path.join(folder, stdout) if stdout else out_path  # curl may give a bare name
    finish(ok, cancelled, code, path, "\n".join(log))


def download_wget(msg, folder, out_path):
    # wget can't take headers on stdin, so they go in a private temp wgetrc.
    fd, rc_path = tempfile.mkstemp(prefix="dl-wgetrc-", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if msg.get("referrer"):
                f.write(f"referer = {one_line(msg['referrer'])}\n")
            if msg.get("userAgent"):
                f.write(f"user_agent = {one_line(msg['userAgent'])}\n")
            if msg.get("cookie"):
                f.write(f"header = Cookie: {one_line(msg['cookie'])}\n")

        args = [
            find_tool("wget"),
            f"--config={rc_path}",
            "--progress=dot",
            "--tries=3", "--waitretry=2",
        ]
        if out_path:
            args += ["--output-document", out_path]
        else:
            args += ["--directory-prefix", folder, "--content-disposition"]
        args += split_extra(msg.get("extraArgs"))
        args += ["--input-file", "-"]  # URL on stdin, out of the process list

        env = {**os.environ, "LC_ALL": "C"}  # stable, parseable messages
        parser = WgetParser()
        code, cancelled, log, _ = run_engine(args, one_line(msg["url"]) + "\n", parser, env=env)
    finally:
        remove_quietly(rc_path)

    path = out_path or parser.path
    ok = code == 0 and not cancelled
    if not ok:
        remove_quietly(path)
    errors = [l for l in log if "ERROR" in l or "failed" in l.lower()] or log[-3:]
    finish(ok, cancelled, code, path, "\n".join(errors))


def download_aria2c(msg, folder, out_path):
    # aria2c reads the URL and its per-download options from stdin.
    entry = [one_line(msg["url"]), f"  dir={folder}"]
    if out_path:
        entry.append(f"  out={os.path.basename(out_path)}")
    if msg.get("referrer"):
        entry.append(f"  referer={one_line(msg['referrer'])}")
    if msg.get("userAgent"):
        entry.append(f"  user-agent={one_line(msg['userAgent'])}")
    if msg.get("cookie"):
        entry.append(f"  header=Cookie: {one_line(msg['cookie'])}")

    args = [
        find_tool("aria2c"),
        "--enable-color=false",
        "--summary-interval=1",  # one progress readout per second
        "--console-log-level=error",
        "--file-allocation=none",
        "--max-tries=3", "--retry-wait=2",
        "--remote-time=true",
    ]
    args += split_extra(msg.get("extraArgs"))
    args += ["--input-file=-"]

    parser = Aria2Parser()
    code, cancelled, log, _ = run_engine(args, "\n".join(entry) + "\n", parser,
                                         progress_on_stderr=False)
    path = parser.path or out_path
    ok = code == 0 and not cancelled and parser.result_ok is not False
    if not ok and path:
        remove_quietly(path, path + ".aria2")  # partial file and resume-control file
    errors = []
    for line in log:
        m = re.search(r"errorCode=\d+\s+(?:URI=\S+\s*)?(.*)", line)
        if m and m.group(1):
            errors.append(m.group(1))
    finish(ok, cancelled, code, path, errors[-1] if errors else "\n".join(log[-3:]))


def jd_base(msg):
    port = int(msg.get("jdPort") or 9666)
    if not 0 < port < 65536:
        raise ValueError(f"Bad JDownloader port: {port}")
    return f"http://127.0.0.1:{port}"


def jd_check(msg, timeout=3):
    """True if JDownloader's Click'n'Load listener answers."""
    try:
        with urllib.request.urlopen(jd_base(msg) + "/jdcheck.js", timeout=timeout) as r:
            return b"jdownloader" in r.read(200)
    except (urllib.error.URLError, OSError):
        return False


def download_jdownloader(msg, folder_raw):
    """Send the link to a running JDownloader 2 through Click'n'Load
    (the FlashGot endpoint). JDownloader then owns the download, so there is
    no progress or cancel from here."""
    if not jd_check(msg):
        send({"type": "error", "fallback": True,
              "error": f"JDownloader isn't answering on {jd_base(msg)}. "
                       "Is it running, with Click'n'Load enabled?"})
        return
    fields = {
        "urls": one_line(msg["url"]),
        "referer": one_line(msg.get("referrer") or ""),
        "source": one_line(msg.get("referrer") or ""),
        "autostart": "1" if msg.get("jdAutostart", True) else "0",
    }
    if msg.get("cookie"):
        fields["cookies"] = one_line(msg["cookie"])
    name = safe_name(msg.get("filename"))
    if name:
        fields["fnames"] = name
    if (folder_raw or "").strip():
        # Only override JDownloader's own folder when the user set one.
        fields["dir"] = resolve_folder(folder_raw)

    send({"type": "started", "name": name or msg["url"]})
    req = urllib.request.Request(
        jd_base(msg) + "/flashgot",
        data=urllib.parse.urlencode(fields).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # may wait on a JD permission prompt
            body = r.read(500).decode("utf-8", "replace").strip()
            code = r.status
    except urllib.error.HTTPError as e:
        finish(False, False, e.code, "", f"JDownloader refused the link (HTTP {e.code} {e.reason})")
        return
    except (urllib.error.URLError, OSError) as e:
        send({"type": "error", "fallback": True, "error": f"Couldn't reach JDownloader: {e}"})
        return
    send({"type": "done", "ok": True, "handedOff": True, "cancelled": False,
          "code": code, "path": fields.get("dir", ""), "error": "",
          "note": body[:200]})


def handle_download(msg):
    url = msg.get("url", "")
    if not re.match(r"^(https?|ftp)://", url, re.I):
        send({"type": "error", "error": f"Unsupported URL scheme: {url[:100]}"})
        return
    engine = msg.get("engine") or "curl"
    if engine not in ENGINES:
        send({"type": "error", "error": f"Unknown download engine: {engine}"})
        return
    if engine == "jdownloader":
        download_jdownloader(msg, msg.get("folder"))
        return

    tool = find_tool(engine, required=False)
    if not tool:
        send({"type": "error", "fallback": True, "error": f"{engine} is not installed"})
        return

    folder = resolve_folder(msg.get("folder"))
    name = safe_name(msg.get("filename"))
    out_path = None
    if name:
        out_path = unique_path(folder, name)
        if os.path.dirname(os.path.abspath(out_path)) != folder:
            send({"type": "error", "error": "Refusing to write outside the download folder"})
            return

    send({"type": "started", "name": os.path.basename(out_path) if out_path else url})
    {"curl": download_curl, "wget": download_wget, "aria2c": download_aria2c}[engine](
        msg, folder, out_path)


# ---------------------------------------------------------------- other actions

def handle_ping(msg):
    engines = {}
    for name in ("curl", "wget", "aria2c"):
        path = find_tool(name, required=False)
        engines[name] = {"ok": bool(path), "detail": tool_version(path) if path else "not installed"}
    try:
        jd_ok = jd_check(msg, timeout=2)
        engines["jdownloader"] = {
            "ok": jd_ok,
            "detail": f"running on {jd_base(msg)}" if jd_ok else f"not answering on {jd_base(msg)}",
        }
    except ValueError as e:
        engines["jdownloader"] = {"ok": False, "detail": str(e)}
    send({
        "ok": True,
        "engines": engines,
        "folder": resolve_folder(msg.get("folder")),
    })


def handle_reveal(msg):
    """Show a finished download in Finder / Explorer / the file manager."""
    path = os.path.abspath(msg.get("path") or "")
    if not os.path.exists(path):
        send({"ok": False, "error": "File no longer exists"})
        return
    if IS_WIN:
        subprocess.Popen(f'explorer /select,"{path}"', **_popen_flags())
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])
    send({"ok": True})


def main():
    try:
        msg = read_message()
        if not msg:
            return
        action = msg.get("action")
        if action == "ping":
            handle_ping(msg)
        elif action == "download":
            handle_download(msg)
        elif action == "reveal":
            handle_reveal(msg)
        else:
            send({"type": "error", "ok": False, "error": f"Unknown action: {action}"})
    except Exception as e:  # report anything unexpected to the extension
        send({"type": "error", "ok": False, "error": f"{type(e).__name__}: {e}"})


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    # Exit immediately: the cancel-watcher thread may still be blocked reading
    # stdin, which would otherwise crash interpreter shutdown.
    os._exit(0)
