#!/usr/bin/env python3
"""Offline Share - move files between laptops and phones with no internet,
no USB cable and no pendrive.

Run it on one laptop, open the shown address (or scan the QR code) on any other
device on the same network or hotspot, type the PIN, and send files either way.
Pure Python standard library: nothing to install.

    python share.py                 start sharing (terminal)
    python share.py app             one-click mode: app window, no terminal
    python share.py find           list other Offline Share devices nearby
    python share.py hotspot         create a Wi-Fi hotspot (when there is no router)
"""
import argparse
import hashlib
import hmac
import email.utils
import http.client
import http.cookies
import json
import mimetypes
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import string
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import qr

APP = "Offline Share"
DISCOVERY_PORT = 53318
HERE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).resolve().parent)  # _MEIPASS: packaged .exe
CHUNK = 1 << 20
REQUEST_TTL = 300  # seconds a "may I send these files?" request waits for an answer
SPACE_MARGIN = 100 * 1024 * 1024  # always keep this much disk free
STALE_PARTIAL_DAYS = 3  # unfinished uploads older than this are deleted at start


class State:
    """Everything the server shares between request threads."""

    def __init__(self):
        self.id = secrets.token_hex(4)
        self.name = socket.gethostname()
        self.mdns_name = ""
        self.pin = ""
        self.port = 8765
        self.tls = False
        self.ips = []
        self.no_network = False
        self.old_share = frozenset()  # files already on disk at start: kept out of this session's lists
        self.old_inbox = frozenset()
        self.requests = {}        # "may I send these files?" batches: id -> dict
        self.trusted = set()      # device tokens allowed to send without asking again this run
        self.auto_accept = False  # --auto-accept: skip the prompt entirely
        self.no_browser = False
        self.app_mode = False     # one-click app: use an app-style window
        self.quit_on_close = False
        self.host_ping = 0.0      # last time the host's page asked for requests (= window is open)
        self.last_wake = 0.0
        self.activity = 0.0       # last upload activity
        self.bye_at = 0.0
        self.finished = {}        # uid -> (time, request id): lets a retried last chunk succeed
        self.events = []          # recent arrivals, polled by the host window
        self.seq = 0
        self.sound = True
        self.inbox = Path(".")
        self.share = Path(".")
        self.page = b""
        self.tokens = set()
        self.seen_ips = set()
        self.clips = []
        self.peers = {}
        self.uploads = {}
        self.locks = {}
        self.fails = {}
        self.lock = threading.Lock()


S = State()


# ----------------------------------------------------------------- helpers
def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%d %s" % (n, unit) if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1024.0


def normalize_pin(s):
    """Keep only digits, accepting any script (e.g. Hindi digits from a phone keyboard)."""
    out = ""
    for c in str(s):
        try:
            out += str(unicodedata.digit(c))
        except (ValueError, TypeError):
            pass
    return out


def clean_part(s):
    s = re.sub(r'[\x00-\x1f<>:"|?*\\/]', "", str(s)).strip().strip(".")
    return s[:150] or "_"


def safe_parts(rel):
    return [clean_part(p) for p in re.split(r"[\\/]+", rel) if p not in ("", ".", "..")]


def unique_path(p):
    if not p.exists():
        return p
    stem, suf, i = p.stem, p.suffix, 1
    while True:
        cand = p.with_name("%s (%d)%s" % (stem, i, suf))
        if not cand.exists():
            return cand
        i += 1


def resolve_inside(base, rel):
    base_r = base.resolve()
    p = (base_r / rel).resolve()
    if p != base_r and base_r not in p.parents:
        return None
    if ".partial" in p.relative_to(base_r).parts:
        return None
    return p


def file_key(rel, st):
    return (rel, st.st_size, st.st_mtime_ns)


def snapshot(base):
    """Identify every file already on disk, so earlier sessions' files can be kept out of this session."""
    keys = set()
    if base.exists():
        for p in base.rglob("*"):
            if p.is_file() and ".partial" not in p.relative_to(base).parts:
                keys.add(file_key(p.relative_to(base).as_posix(), p.stat()))
    return frozenset(keys)


def list_files(base, hidden=frozenset()):
    out = []
    if base.exists():
        for p in base.rglob("*"):
            if p.is_file() and ".partial" not in p.relative_to(base).parts:
                st = p.stat()
                rel = p.relative_to(base).as_posix()
                if file_key(rel, st) in hidden:
                    continue
                out.append({"path": rel, "size": st.st_size, "mtime": st.st_mtime})
    out.sort(key=lambda f: f["mtime"], reverse=True)
    return out[:500]


def from_earlier_session(p):
    """True for a shared file that was already on disk when this session started."""
    try:
        return file_key(p.relative_to(S.share.resolve()).as_posix(), p.stat()) in S.old_share
    except (OSError, ValueError):
        return False


def local_ips():
    found = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        found.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    for cmd, rx in ((["ip", "-4", "-o", "addr"], r"inet (\d+\.\d+\.\d+\.\d+)"),
                    (["ipconfig"], r"IPv4[^:\n]*:\s*(\d+\.\d+\.\d+\.\d+)"),
                    (["ifconfig"], r"inet (\d+\.\d+\.\d+\.\d+)")):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
            found += re.findall(rx, out)
        except (OSError, subprocess.SubprocessError):
            pass

    def rank(ip):
        if ip.startswith("192.168.") or ip.startswith("10.") or re.match(r"172\.(1[6-9]|2\d|3[01])\.", ip):
            return 0
        return 2 if ip.startswith("169.254.") else 1

    uniq = []
    for ip in found:
        if not ip.startswith("127.") and ip not in uniq:
            uniq.append(ip)
    uniq.sort(key=rank)
    return uniq or ["127.0.0.1"]


def is_hotspot_ip(ip):
    """Addresses this laptop gets when IT hosts a hotspot (Windows 192.168.137.x, Linux nmcli 10.42.0.x)."""
    return ip.startswith("192.168.137.") or ip.startswith("10.42.0.")


def base_url(ip=None):
    return "%s://%s:%d/" % ("https" if S.tls else "http", ip or S.ips[0], S.port)


# ------------------------------------------------- app window and approvals
def browser_candidates():
    """Installed Chrome/Edge/Brave, which can show the page as a tab-less app window."""
    override = os.environ.get("OFFLINESHARE_BROWSER")
    if override:
        return [override]
    if os.name == "nt":
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rels = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe"]
        found = [os.path.join(r, rel) for rel in rels for r in roots if r]
    elif sys.platform == "darwin":
        found = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                 "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"]
    else:
        found = [shutil.which(n) for n in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser")]
    return [p for p in found if p and os.path.exists(p)]


def open_window(url, app_mode=False):
    """Open the page. app_mode gives an app-style window (no tabs or address bar) when Edge/Chrome exists."""
    if app_mode:
        for exe in browser_candidates():
            try:
                subprocess.Popen([exe, "--app=" + url, "--window-size=560,900"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except OSError:
                continue
    try:
        return webbrowser.open(url)
    except Exception:
        return False


def find_running(start=8765):
    """Port of an Offline Share already running on this computer, or None."""
    for port in range(start, start + 20):
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=0.6)
            c.request("GET", "/api/info")
            d = json.loads(c.getresponse().read() or b"{}")
            c.close()
            if d.get("app") == "offline-share":
                return port
        except (OSError, ValueError, http.client.HTTPException):
            continue
    return None


def wake_host():
    """Somebody wants to send and no Offline Share window is open here: bring one up."""
    now = time.time()
    if S.no_browser or now - S.host_ping < 8 or now - S.last_wake < 30:
        return
    S.last_wake = now
    open_window(base_url("127.0.0.1"), S.app_mode)


def quit_watch():
    """One-click mode: once the window is closed (and no transfer is running) stop sharing."""
    while True:
        time.sleep(2)
        if not S.bye_at:
            continue
        if S.host_ping > S.bye_at:
            S.bye_at = 0  # the page came back (it was only reloaded)
        elif time.time() - S.bye_at > 10 and time.time() - S.activity > 30:
            print("  Window closed. Stopping.")
            os._exit(0)


# ------------------------------------------------ byte ranges, space, events
def ranges_add(ranges, a, b):
    """Merge [a, b) into a sorted list of non-overlapping, non-touching (start, end) ranges."""
    if b <= a:
        return ranges
    out, placed = [], False
    for x, y in ranges:
        if y < a:
            out.append((x, y))
        elif b < x:
            if not placed:
                out.append((a, b))
                placed = True
            out.append((x, y))
        else:
            a, b = min(a, x), max(b, y)
    if not placed:
        out.append((a, b))
    return out


def ranges_covered(ranges):
    return sum(y - x for x, y in ranges)


def ranges_prefix(ranges):
    return ranges[0][1] if ranges and ranges[0][0] == 0 else 0


def load_ranges(path, size):
    ranges = []
    try:
        for line in path.read_text().splitlines():
            a, b = (int(v) for v in line.split())
            if 0 <= a < b <= size:
                ranges = ranges_add(ranges, a, b)
    except (OSError, ValueError):
        pass
    return ranges


def live_received(up):
    return min(up["size"], ranges_covered(up["ranges"]) + sum(list(up["inflight"].values())))


def reserved_bytes():
    """Disk space promised to accepted batches that are still arriving."""
    now, total, active = time.time(), 0, {}
    for up in list(S.uploads.values()):
        if up.get("req"):
            active[up["req"]] = active.get(up["req"], 0) + live_received(up)
    for rid, r in list(S.requests.items()):
        if r["status"] == "accepted" and now - r.get("touched", r["created"]) < 900:
            total += max(0, r["total"] - r.get("done_bytes", 0) - active.get(rid, 0))
    return total


def space_available():
    try:
        free = shutil.disk_usage(S.inbox).free
    except OSError:
        return 0
    return free - reserved_bytes() - SPACE_MARGIN


def record_event(kind, **kw):
    with S.lock:
        S.seq += 1
        ev = dict(kw, n=S.seq, kind=kind, ts=time.time())
        S.events.append(ev)
        del S.events[:-100]
    return ev


def play_sound():
    """A sound on this computer (works even when the window is minimised)."""
    if not S.sound:
        return

    def run():
        try:
            cmd = os.environ.get("OFFLINESHARE_SOUND_CMD")
            if cmd:
                subprocess.Popen([cmd])
            elif os.name == "nt":
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            elif sys.platform == "darwin":
                subprocess.Popen(["afplay", "/System/Library/Sounds/Glass.aiff"])
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


def open_in_file_manager(path, reveal=False):
    path = str(path)
    try:
        override = os.environ.get("OFFLINESHARE_OPEN_CMD")
        if override:
            subprocess.Popen([override, path, "reveal" if reveal else "open"])
        elif os.name == "nt":
            if reveal:
                subprocess.Popen('explorer /select,"%s"' % path)
            else:
                os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path] if reveal else ["open", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) if reveal else path])
        return True
    except (OSError, AttributeError):
        return False


def file_arrived(up, dest):
    rel = dest.relative_to(up["base"]).as_posix()
    print("  v received %s (%s) from %s" % (rel, human(up["size"]), up["ip"]))
    record_event("file", name=rel, size=up["size"], sender=up["sender"] or "", ip=up["ip"])
    req = S.requests.get(up["req"]) if up["req"] else None
    if req is None:
        play_sound()
        return
    with S.lock:
        req["done_bytes"] = req.get("done_bytes", 0) + up["size"]
        req["touched"] = time.time()
        req.setdefault("done_keys", set()).add(up["key"])
        complete = len(req["done_keys"]) >= req["count"] and not req.get("announced")
        if complete:
            req["announced"] = True
    if complete:
        record_event("batch", count=req["count"], total=req["total"], sender=req["sender"], ip=req["ip"])
        play_sound()


def clean_stale_partials():
    cutoff = time.time() - STALE_PARTIAL_DAYS * 86400
    for base in (S.inbox, S.share):
        d = base / ".partial"
        if d.is_dir():
            for f in d.iterdir():
                try:
                    if f.is_file() and f.stat().st_mtime < cutoff:
                        f.unlink()
                except OSError:
                    pass


def expire_requests():
    now = time.time()
    for rid, r in list(S.requests.items()):
        if r["status"] == "pending" and now - r["created"] > REQUEST_TTL:
            r["status"] = "expired"
        if r["status"] in ("rejected", "expired", "cancelled") and now - r["created"] > 3600:
            S.requests.pop(rid, None)


# --------------------------------------------------------------- discovery
def listen_for_peers(on_peer, stop=None):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    s.bind(("", DISCOVERY_PORT))
    s.settimeout(1.0)
    while not (stop and stop.is_set()):
        try:
            data, addr = s.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            return
        try:
            d = json.loads(data.decode("utf-8"))
            if d.get("app") == "offline-share":
                on_peer(d, addr[0])
        except (ValueError, UnicodeDecodeError):
            pass


def start_discovery():
    def on_peer(d, ip):
        if d.get("id") != S.id:
            S.peers[d["id"]] = {"name": str(d.get("name", "?"))[:60], "ip": ip, "port": int(d.get("port", 0)),
                                "tls": bool(d.get("tls")), "seen": time.time()}

    def beacon():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        while True:
            msg = json.dumps({"app": "offline-share", "id": S.id, "name": S.name,
                              "port": S.port, "tls": S.tls}).encode()
            targets = {"255.255.255.255", "127.255.255.255"}
            targets |= {ip.rsplit(".", 1)[0] + ".255" for ip in S.ips if not ip.startswith("127.")}
            for t in targets:
                try:
                    s.sendto(msg, (t, DISCOVERY_PORT))
                except OSError:
                    pass
            time.sleep(3)

    def listener():
        try:
            listen_for_peers(on_peer)
        except OSError as e:
            print("  (device discovery is off: %s)" % e)

    threading.Thread(target=beacon, daemon=True).start()
    threading.Thread(target=listener, daemon=True).start()


# ------------------------------------------------------------------ <name>.local (best effort)
MDNS_PORT = 5353


def mdns_label(name):
    """'Shop PC' -> 'shop-pc' (letters, digits and hyphens only)."""
    out = "".join(c if c.isalnum() and c.isascii() else "-" for c in str(name).lower())
    return "-".join(x for x in out.split("-") if x)[:40] or "offlineshare"


def mdns_parse_query(data):
    """Return [(name, qtype)] for the questions in a DNS packet, or [] if it is not a query."""
    try:
        if len(data) < 12 or data[2] & 0x80:
            return []
        qd = int.from_bytes(data[4:6], "big")
        pos, out = 12, []
        for _ in range(qd):
            labels = []
            while True:
                n = data[pos]
                if n == 0:
                    pos += 1
                    break
                if n & 0xC0:
                    return out
                labels.append(data[pos + 1:pos + 1 + n].decode("ascii", "replace").lower())
                pos += 1 + n
            out.append((".".join(labels), int.from_bytes(data[pos:pos + 2], "big")))
            pos += 4
        return out
    except (IndexError, ValueError):
        return []


def mdns_answer(host, ip, qid=0):
    name = b"".join(bytes([len(x)]) + x.encode() for x in host.split(".")) + b"\0"
    return (qid.to_bytes(2, "big") + b"\x84\x00" + b"\x00\x00\x00\x01\x00\x00\x00\x00" + name +
            b"\x00\x01\x80\x01" + (120).to_bytes(4, "big") + b"\x00\x04" + socket.inet_aton(ip))


def start_mdns():
    """Answer 'name.local' with this laptop's address. Many networks (and Android Chrome) ignore this; it is a convenience."""
    S.mdns_name = mdns_label(S.name) + ".local"
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("", MDNS_PORT))
    except OSError:
        S.mdns_name = ""
        return
    for ip in S.ips:
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton("224.0.0.251") + socket.inet_aton(ip))
        except OSError:
            pass

    def loop():
        while True:
            try:
                data, addr = sock.recvfrom(1500)
                if not any(n == S.mdns_name and t in (1, 255) for n, t in mdns_parse_query(data)):
                    continue
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)   # which of our addresses faces this asker?
                try:
                    probe.connect((addr[0], 9)); mine = probe.getsockname()[0]
                except OSError:
                    mine = S.ips[0]
                finally:
                    probe.close()
                if mine.startswith("0."):
                    mine = S.ips[0]
                qid = int.from_bytes(data[:2], "big")
                sock.sendto(mdns_answer(S.mdns_name, mine, qid), addr)
                sock.sendto(mdns_answer(S.mdns_name, mine, 0), ("224.0.0.251", MDNS_PORT))
            except OSError:
                time.sleep(1)

    threading.Thread(target=loop, daemon=True).start()


# ------------------------------------------------------------------ server
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OfflineShare/1.0"

    def log_message(self, *args):
        pass

    # --- small utilities
    def ip(self):
        return self.client_address[0]

    def is_host(self):
        return self.ip() in ("127.0.0.1", "::1")

    def token(self):
        m = http.cookies.SimpleCookie(self.headers.get("Cookie", "")).get("os_token")
        return m.value if m else None

    def authed(self):
        if self.is_host():
            return True
        c = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
        m = c.get("os_token")
        return bool(m and m.value in S.tokens)

    def send_bytes(self, code, body, ctype, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code=200, extra=()):
        self.send_bytes(code, json.dumps(obj).encode(), "application/json; charset=utf-8", extra)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1_000_000:
            raise ValueError("body too large")
        self._body_done = True
        return json.loads(self.rfile.read(n) or b"{}")

    def drain_body(self):
        """Throw away a request body nobody read, so it cannot corrupt the next request on this connection."""
        if self.command in ("POST", "PUT", "DELETE") and not self.close_connection and not getattr(self, "_body_done", True):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                self.close_connection = True
            elif n:
                self.rfile.read(n)
        self._body_done = True

    # --- routing
    def do_GET(self):
        self.route()

    do_HEAD = do_GET

    def do_POST(self):
        self.route()

    def do_PUT(self):
        self.route()

    def do_DELETE(self):
        self.route()

    def route(self):
        self._body_done = False
        try:
            self._route()
        finally:
            try:
                self.drain_body()
            except (OSError, ValueError):
                self.close_connection = True

    def _route(self):
        try:
            u = urllib.parse.urlsplit(self.path)
            path = urllib.parse.unquote(u.path)
            q = urllib.parse.parse_qs(u.query)
            m = self.command
            if m in ("GET", "HEAD") and path == "/":
                return self.send_bytes(200, S.page, "text/html; charset=utf-8")
            if m == "GET" and path == "/api/info":
                return self.info()
            if m == "GET" and path == "/api/qr.svg":
                text = (q.get("text") or [""])[0][:200]
                return self.send_bytes(200, qr.to_svg(qr.make_qr(text or " ")).encode(), "image/svg+xml")
            if m == "POST" and path == "/api/auth":
                return self.auth()
            if not self.authed():
                if m in ("POST", "PUT"):
                    self.close_connection = True
                return self.json({"error": "auth"}, 401)
            if m == "GET" and path == "/api/files":
                return self.json({"files": list_files(S.share, S.old_share)})
            if m == "GET" and path == "/api/received":
                return self.json({"files": list_files(S.inbox, S.old_inbox)} if self.is_host() else {"files": []})
            if m == "GET" and path == "/api/peers":
                now = time.time()
                peers = [dict(p, url="%s://%s:%d/" % ("https" if p["tls"] else "http", p["ip"], p["port"]))
                         for p in S.peers.values() if now - p["seen"] < 12]
                return self.json({"peers": peers})
            if m == "GET" and path == "/api/clip":
                return self.json({"items": S.clips})
            if m == "POST" and path == "/api/clip":
                text = str(self.read_json().get("text", ""))[:200_000]
                if text:
                    S.clips.insert(0, {"text": text, "ts": time.time(), "from": self.ip()})
                    del S.clips[20:]
                return self.json({"ok": True})
            seg = path.strip("/").split("/")
            if m == "POST" and path == "/api/send/request":
                return self.send_request()
            if m == "GET" and len(seg) == 3 and seg[:2] == ["api", "send"]:
                return self.send_status(seg[2])
            if m == "POST" and len(seg) == 4 and seg[:2] == ["api", "send"] and seg[3] == "cancel":
                return self.send_cancel(seg[2])
            if m == "GET" and path == "/api/requests":
                return self.list_requests()
            if m == "POST" and len(seg) == 3 and seg[:2] == ["api", "requests"]:
                return self.answer_request(seg[2])
            if m == "POST" and path == "/api/open":
                return self.open_folder()
            if m == "POST" and path == "/api/settings":
                if not self.is_host():
                    return self.json({"error": "host only"}, 403)
                S.sound = bool(self.read_json().get("sound", S.sound))
                return self.json({"sound": S.sound})
            if m == "POST" and path == "/api/bye":  # the host window was closed (sent by the page itself)
                if self.is_host() and S.quit_on_close:
                    S.bye_at = time.time()
                return self.json({"ok": True})
            if m == "POST" and path == "/api/quit":
                if not self.is_host():
                    return self.json({"error": "host only"}, 403)
                self.json({"ok": True})
                print("  Stopped from the window.")
                threading.Timer(0.4, os._exit, [0]).start()
                return
            if m == "POST" and path == "/api/upload/init":
                return self.upload_init()
            if m == "PUT" and path.startswith("/api/upload/"):
                return self.upload_put(path.rsplit("/", 1)[1], q)
            if m == "DELETE" and path == "/api/shared":
                return self.delete_shared((q.get("path") or [""])[0])
            if m in ("GET", "HEAD") and path.startswith("/d/"):
                return self.download(path[3:])
            if m == "GET" and path == "/zip":
                return self.zip_all()
            self.json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionError, ssl.SSLError):
            self.close_connection = True
        except Exception as e:  # keep the server alive whatever a client sends
            self.close_connection = True
            try:
                self.json({"error": str(e)}, 500)
            except OSError:
                pass

    # --- endpoints
    def info(self):
        d = {"app": "offline-share", "name": S.name, "session": S.id[:4].upper(), "authed": self.authed(),
             "is_host": self.is_host(), "tls": S.tls}
        if d["authed"] and d["is_host"]:
            d.update(quit_on_close=S.quit_on_close, host_open=time.time() - S.host_ping < 6, pin=S.pin, urls=[base_url(ip) for ip in S.ips], hotspot=[is_hotspot_ip(ip) for ip in S.ips], no_network=S.no_network,
                     devices=len([x for x in S.seen_ips if not x.startswith("127.")]),
                     mdns=("%s://%s:%d/" % ("https" if S.tls else "http", S.mdns_name, S.port)) if S.mdns_name else "",
                     inbox=str(S.inbox), share=str(S.share))
        self.json(d)

    def auth(self):
        ip, now = self.ip(), time.time()
        with S.lock:
            count, until = S.fails.get(ip, (0, 0))
            if until > now:
                self.close_connection = True
                return self.json({"error": "locked", "wait": int(until - now) + 1}, 429)
        pin = normalize_pin(self.read_json().get("pin", ""))
        if hmac.compare_digest(pin.encode(), normalize_pin(S.pin).encode()):
            tok = secrets.token_urlsafe(24)
            with S.lock:
                S.tokens.add(tok)
                S.fails.pop(ip, None)
                first = ip not in S.seen_ips
                S.seen_ips.add(ip)
            if first:
                print("  + device connected: %s" % ip)
            return self.json({"ok": True}, extra=[("Set-Cookie", "os_token=%s; Path=/; SameSite=Strict; HttpOnly" % tok)])
        with S.lock:
            count += 1
            S.fails[ip] = (count, now + 30 if count >= 5 else 0)
            if count >= 5:
                S.fails[ip] = (0, now + 30)
        self.json({"error": "wrong pin"}, 403)

    # --- "may I send you these files?"
    def send_request(self):
        if self.is_host():
            return self.json({"error": "the host does not need to ask"}, 400)
        b = self.read_json()
        files = b.get("files")
        if not isinstance(files, list) or not files:
            return self.json({"error": "no files"}, 400)
        if len(files) > 3000:
            return self.json({"error": "too many files at once (limit 3000). Send them in smaller groups."}, 400)
        manifest, names, total = {}, [], 0
        try:
            for f in files:
                size = int(f.get("size", 0))
                if size < 0:
                    raise ValueError("bad size")
                key = "/".join(safe_parts(str(f.get("rel") or "")) or [clean_part(f.get("name", "file"))])
                if key not in manifest:
                    names.append(key)
                    total += size
                manifest[key] = size
        except (TypeError, ValueError, AttributeError):
            return self.json({"error": "bad file list"}, 400)
        sender = clean_part(b["sender"]) if str(b.get("sender", "")).strip() else ""
        avail = space_available()
        if total > avail:
            print("  ! %s wants to send %s but only %s is free: refused automatically." % (sender or self.ip(), human(total), human(max(avail, 0))))
            return self.json({"id": None, "status": "no_space", "needed": total, "free": max(avail, 0)})
        token = self.token()
        status = "accepted" if (S.auto_accept or token in S.trusted) else "pending"
        rid = secrets.token_hex(6)
        S.requests[rid] = {"id": rid, "token": token, "ip": self.ip(), "sender": sender, "manifest": manifest,
                           "count": len(manifest), "total": total, "names": [n.split("/")[-1] for n in names[:6]],
                           "status": status, "created": time.time(), "touched": time.time(),
                           "done_bytes": 0, "done_keys": set()}
        if status == "pending":
            print("  ? %s (%s) wants to send %d file(s), %s. Answer in the Offline Share window."
                  % (sender or "A device", self.ip(), len(manifest), human(total)))
            wake_host()
        self.json({"id": rid, "status": status})

    def send_status(self, rid):
        expire_requests()
        r = S.requests.get(rid)
        if not r or not (self.is_host() or r["token"] == self.token()):
            return self.json({"error": "not found"}, 404)
        self.json({"status": r["status"]})

    def send_cancel(self, rid):
        r = S.requests.get(rid)
        if not r or r["token"] != self.token():
            return self.json({"error": "not found"}, 404)
        if r["status"] == "pending":
            r["status"] = "cancelled"
        self.json({"status": r["status"]})

    def list_requests(self):
        if not self.is_host():
            return self.json({"error": "host only"}, 403)
        S.host_ping = time.time()
        expire_requests()
        pending = [{k: r[k] for k in ("id", "ip", "sender", "count", "total", "names")}
                   for r in S.requests.values() if r["status"] == "pending"]
        active = [{"id": uid, "name": up["name"], "size": up["size"], "received": live_received(up), "sender": up["sender"],
                   "ip": up["ip"], "started": up["started"]} for uid, up in list(S.uploads.items()) if up["target"] == "inbox"]
        self.json({"requests": pending, "active": active, "events": S.events[-20:], "seq": S.seq,
                   "free": max(space_available(), 0), "sound": S.sound})

    def answer_request(self, rid):
        if not self.is_host():
            return self.json({"error": "host only"}, 403)
        action = str(self.read_json().get("action", ""))
        r = S.requests.get(rid)
        if not r or r["status"] != "pending" or action not in ("accept", "reject", "accept_all"):
            return self.json({"error": "not found or already answered"}, 404)
        if action != "reject" and r["total"] > space_available():
            return self.json({"error": "not enough free space", "needed": r["total"], "free": max(space_available(), 0)}, 507)
        if action == "reject":
            r["status"] = "rejected"
        else:
            r["status"] = "accepted"
            r["touched"] = time.time()
            if action == "accept_all" and r["token"]:
                S.trusted.add(r["token"])
                for other in S.requests.values():
                    if other["status"] == "pending" and other["token"] == r["token"]:
                        other["status"] = "accepted"
        self.json({"status": r["status"]})

    def open_folder(self):
        if not self.is_host():
            return self.json({"error": "host only"}, 403)
        b = self.read_json()
        what = b.get("what")
        if what == "file":
            p = resolve_inside(S.inbox, str(b.get("path", "")))
            if not p or not p.is_file():
                return self.json({"error": "not found"}, 404)
            return self.json({"ok": open_in_file_manager(p, reveal=True)})
        target = S.share if what == "shared" else S.inbox
        self.json({"ok": open_in_file_manager(target)})

    def upload_init(self):
        b = self.read_json()
        S.activity = time.time()
        target = "share" if b.get("target") == "share" else "inbox"
        if target == "share" and not self.is_host():
            return self.json({"error": "only the host can add shared files"}, 403)
        base = S.share if target == "share" else S.inbox
        size = int(b.get("size", 0))
        if size < 0:
            return self.json({"error": "bad size"}, 400)
        rel = str(b.get("rel") or "")
        parts = safe_parts(rel) or [clean_part(b.get("name", "file"))]
        req = S.requests.get(str(b.get("batch", "")))
        if req is not None and (req["status"] != "accepted" or req["token"] != self.token()):
            req = None
        if target == "inbox" and not self.is_host():
            if req is None and not S.auto_accept:
                return self.json({"error": "not approved"}, 403)
            if req is not None and req["manifest"].get("/".join(parts)) != size:
                return self.json({"error": "not approved"}, 403)
        if req is not None:
            sender = req["sender"] or None
        else:
            sender = clean_part(b["sender"]) if target == "inbox" and str(b.get("sender", "")).strip() else None
        dest = resolve_inside(base, "/".join(([sender] if sender else []) + parts))
        if dest is None:
            return self.json({"error": "bad path"}, 400)
        rid = req["id"] if req is not None else None
        uid = hashlib.sha1(("%s|%s|%d|%s" % (target, dest, size, b.get("mtime", 0))).encode()).hexdigest()[:20]
        fin = S.finished.get(uid)
        if fin and time.time() - fin[0] < 120 and fin[1] == rid:  # retry of an upload that just completed
            return self.json({"id": uid, "offset": size, "ranges": [[0, size]] if size else [], "received": size, "done": True})
        part = base / ".partial" / (uid + ".part")
        side = part.with_suffix(".ranges")
        part.parent.mkdir(parents=True, exist_ok=True)
        up = S.uploads.get(uid)
        if up is not None and not up["finished"]:
            ranges = up["ranges"]
        else:
            ranges = []
            if part.exists():
                psz = part.stat().st_size
                if side.exists():
                    ranges = load_ranges(side, size)
                elif 0 < psz < size:  # partial written by an older, strictly sequential version
                    ranges = [(0, psz)]
                else:
                    part.unlink()
        missing = size - ranges_covered(ranges)
        if shutil.disk_usage(base).free < missing + 50 * 1024 * 1024:
            return self.json({"error": "not enough free disk space on this device"}, 507)
        try:
            with open(part, "r+b" if part.exists() else "wb") as f:
                f.truncate(size)  # reserve the full size now: a full disk is found here, not after hours
        except OSError as e:
            return self.json({"error": "cannot reserve disk space: %s" % e}, 507)
        if not ranges and side.exists():
            side.unlink()
        if up is None or up["finished"]:
            up = S.uploads[uid] = {"dest": dest, "size": size, "part": part, "side": side, "base": base, "ranges": ranges,
                                   "inflight": {}, "lock": threading.Lock(), "finished": False, "req": rid,
                                   "target": target, "name": "/".join(parts), "key": "/".join(parts),
                                   "sender": sender or "", "ip": self.ip(), "started": time.time()}
        if req is not None:
            req["touched"] = time.time()
        self.json({"id": uid, "offset": ranges_prefix(ranges), "ranges": [list(r) for r in ranges],
                   "received": ranges_covered(ranges)})

    def upload_put(self, uid, q):
        length = int(self.headers.get("Content-Length") or 0)
        self._body_done = True  # this handler streams the body itself and closes the connection on any early exit
        up = S.uploads.get(uid)
        fin = S.finished.get(uid)
        if up is None and fin and time.time() - fin[0] < 120:  # the last chunk was retried after it had already completed
            self.close_connection = True
            return self.json({"offset": 0, "done": True})
        if up is None or up["finished"]:
            self.close_connection = True
            return self.json({"error": "unknown upload"}, 404)
        offset = int((q.get("offset") or ["0"])[0])
        if offset < 0 or offset + length > up["size"]:
            self.close_connection = True
            return self.json({"error": "outside the file"}, 400)
        S.activity = time.time()
        up["inflight"][offset] = 0
        try:
            with open(up["part"], "r+b") as f:  # chunks may arrive in any order and in parallel
                f.seek(offset)
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(CHUNK, left))
                    if not chunk:
                        raise ConnectionError("client went away")
                    f.write(chunk)
                    left -= len(chunk)
                    up["inflight"][offset] = length - left
                    S.activity = time.time()
        finally:
            up["inflight"].pop(offset, None)
        done = False
        with up["lock"]:
            if not up["finished"]:
                up["ranges"] = ranges_add(up["ranges"], offset, offset + length)
                if length:
                    with open(up["side"], "a") as sf:
                        sf.write("%d %d\n" % (offset, offset + length))
                if ranges_covered(up["ranges"]) >= up["size"]:
                    dest = unique_path(up["dest"])
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(up["part"]), str(dest))
                    try:
                        up["side"].unlink()
                    except OSError:
                        pass
                    up["finished"] = True
                    S.uploads.pop(uid, None)
                    S.finished[uid] = (time.time(), up["req"])
                    done = True
                    file_arrived(up, dest)
            else:
                done = True
        r = S.requests.get(up["req"]) if up["req"] else None
        if r is not None:
            r["touched"] = time.time()
        self.json({"offset": ranges_prefix(up["ranges"]), "received": ranges_covered(up["ranges"]), "done": done})

    def delete_shared(self, rel):
        if not self.is_host():
            return self.json({"error": "host only"}, 403)
        p = resolve_inside(S.share, rel)
        if not p or not p.is_file() or from_earlier_session(p):
            return self.json({"error": "not found"}, 404)
        p.unlink()
        self.json({"ok": True})

    def download(self, rel):
        p = resolve_inside(S.share, rel)
        if not p or not p.is_file() or from_earlier_session(p):
            return self.json({"error": "not found"}, 404)
        st = p.stat()
        size = st.st_size
        etag = '"%x-%x"' % (size, st.st_mtime_ns)
        lastmod = email.utils.formatdate(st.st_mtime, usegmt=True)
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range", "").strip()
        if_range = self.headers.get("If-Range", "").strip()
        if if_range and if_range not in (etag, lastmod):
            rng = ""  # the file changed since the browser started: send it all again, as the standard says
        m = re.match(r"bytes=(\d*)-(\d*)$", rng)
        if m and (m.group(1) or m.group(2)):
            a, b = m.groups()
            if a == "":
                start = max(0, size - int(b))
            else:
                start = int(a)
                end = min(int(b), size - 1) if b else size - 1
            if start > end or start >= size:
                return self.send_bytes(416, b"", "text/plain", [("Content-Range", "bytes */%d" % size)])
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", lastmod)
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(p.name))
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(p, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def zip_all(self):
        with tempfile.TemporaryFile() as tmp:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
                for f in list_files(S.share, S.old_share):
                    z.write(S.share / f["path"], f["path"])
            size = tmp.tell()
            tmp.seek(0)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", 'attachment; filename="shared-files.zip"')
            self.end_headers()
            shutil.copyfileobj(tmp, self.wfile, CHUNK)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, SO_REUSEADDR lets a second copy bind the same port as a running one, so phones
    # can reach an old copy that has a different PIN. Only allow reuse elsewhere.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        pass  # dropped connections and failed TLS handshakes are routine here


def make_tls_context():
    d = Path.home() / ".offlineshare"
    d.mkdir(exist_ok=True)
    cert, key = d / "cert.pem", d / "key.pem"
    if not cert.exists():
        base = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                "-out", str(cert), "-days", "3650", "-subj", "/CN=offline-share"]
        try:
            r = subprocess.run(base + ["-addext", "subjectAltName=IP:127.0.0.1"], capture_output=True)
            if r.returncode != 0:
                r = subprocess.run(base, capture_output=True)
            if r.returncode != 0:
                raise OSError(r.stderr.decode(errors="replace")[:200])
        except FileNotFoundError:
            sys.exit("--tls needs the 'openssl' command to create a certificate, and it was not found.")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    return ctx


def setup_server(a):
    """Prepare folders and state, open the port and return the server (not yet serving)."""
    home = Path(a.home).expanduser() if a.home else Path.home() / "OfflineShare"
    S.inbox, S.share = home / "Received", home / "Shared"
    S.inbox.mkdir(parents=True, exist_ok=True)
    S.share.mkdir(parents=True, exist_ok=True)
    clean_stale_partials()
    S.old_share, S.old_inbox = snapshot(S.share), snapshot(S.inbox)  # clean session: earlier files stay on disk, unlisted
    S.name = a.name or socket.gethostname()
    S.pin = a.pin or "%06d" % secrets.randbelow(10 ** 6)
    S.tls = getattr(a, "tls", False)
    S.auto_accept = getattr(a, "auto_accept", False)
    S.no_browser = getattr(a, "no_browser", False)
    S.app_mode = getattr(a, "app_mode", False)
    S.quit_on_close = getattr(a, "quit_on_close", False)
    S.ips = sorted(local_ips(), key=lambda ip: 0 if is_hotspot_ip(ip) else 1)  # stable: hotspot first
    S.no_network = not any(not (ip.startswith("127.") or ip.startswith("169.254.")) for ip in S.ips)
    S.page = (HERE / "index.html").read_bytes()
    srv = None
    for port in range(a.port, a.port + 20):
        try:
            srv = Server(("0.0.0.0", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        sys.exit("Could not open any port from %d to %d." % (a.port, a.port + 19))
    S.port = port
    if S.tls:
        srv.socket = make_tls_context().wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    if not getattr(a, "no_discovery", False):
        start_discovery()
    if not getattr(a, "no_mdns", False) and not getattr(a, "no_discovery", False):
        start_mdns()
    if S.quit_on_close:
        threading.Thread(target=quit_watch, daemon=True).start()
    return srv


def print_banner(a):
    print("\n  %s  -  %s" % (APP, S.name))
    print("  " + "-" * 44)
    if S.no_network:
        print("\n  !!! NO NETWORK FOUND on this laptop. Other devices cannot reach it right now. !!!")
        print("  This laptop is not connected to any Wi-Fi/LAN and is not hosting a hotspot (or the hotspot")
        print("  switched itself off). Fix one of these, then stop (Ctrl+C) and run this program again:")
        print("    A) Join your PHONE'S hotspot from this laptop (works with no internet, most reliable), or")
        print("    B) Turn on this laptop's hotspot. Windows often refuses unless the laptop is connected to")
        print("       some network first (a LAN cable or any Wi-Fi), or")
        print("    C) Try: python share.py hotspot")
        print("  The addresses below only work on this same laptop:")
    if len(S.ips) > 1:
        print("  This laptop has %d network addresses. Use the QR code that matches the network the" % len(S.ips))
        print("  other device is on (a phone joined to this laptop's hotspot uses the HOTSPOT one).")
    for ip in S.ips[:3]:
        tag = "   <-- HOTSPOT: for devices that joined this laptop's hotspot" if is_hotspot_ip(ip) else ""
        print("\n  %s%s" % (base_url(ip), tag))
        if not S.no_network:  # a QR code for 127.0.0.1 would only mislead a phone
            print(qr.to_terminal(qr.make_qr(base_url(ip) + "?pin=" + S.pin)))
    if len(S.ips) > 3:
        print("\n  Other addresses: " + "  ".join(base_url(ip) for ip in S.ips[3:]))
    print("\n  PIN : %s     (scan a QR code and you can skip typing it)" % S.pin)
    print("  Session code: %s   (the other device's PIN page shows this too; if it differs, an old copy is running)" % S.id[:4].upper())
    print("  The PIN changes every time this program starts. Always use the newest one.")
    print("  Files you receive are saved in : %s" % S.inbox)
    print("  Files you want to share go in  : %s" % S.share)
    print("  Each run starts clean: files from earlier runs stay saved in those folders but are not listed.")
    if S.tls:
        print("  Encrypted (self-signed): the browser will warn once, choose Advanced > Continue.")
    else:
        print("  Tip: add --tls to encrypt transfers on shared or public Wi-Fi.")
    if S.auto_accept:
        print("  --auto-accept is ON: files from anyone with the PIN are saved without asking.")
    else:
        print("  When a device wants to send files you will be asked to Accept or Reject in the browser window.")
    print("  No Wi-Fi around? Run:  python share.py hotspot")
    print("  Press Ctrl+C to stop.\n")


def cmd_serve(a):
    srv = setup_server(a)
    print_banner(a)
    if not S.no_browser:
        threading.Timer(0.8, open_window, [base_url("127.0.0.1"), False]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.")


def start_tray():
    """Optional tray icon (needs the pystray and Pillow packages). Returns True if it is running. Never raises."""
    try:
        import pystray
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (64, 64), (14, 124, 107))
        d = ImageDraw.Draw(img)
        d.polygon([(32, 12), (52, 36), (40, 36), (40, 52), (24, 52), (24, 36), (12, 36)], fill="white")
        url = base_url("127.0.0.1")

        def quit_app(icon, item):
            icon.stop()
            os._exit(0)
        menu = pystray.Menu(pystray.MenuItem("Open Offline Share", lambda i, it: open_window(url, True), default=True),
                            pystray.MenuItem("Quit (stop sharing)", quit_app))
        icon = pystray.Icon("offlineshare", img, "Offline Share", menu)
        threading.Thread(target=icon.run, daemon=True).start()
        return True
    except Exception as e:  # missing package, no tray on this system, ...
        print("  (tray icon not available: %s)" % e)
        return False


def cmd_app(a):
    """One-click mode: no terminal needed. Opens an app-style window; closing it stops sharing."""
    if sys.stdout is None or sys.stderr is None or getattr(sys, "frozen", False):
        try:  # no console (double-click / .exe): keep a log instead of printing nowhere
            d = Path.home() / ".offlineshare"
            d.mkdir(exist_ok=True)
            sys.stdout = sys.stderr = open(d / "app.log", "a", encoding="utf-8", buffering=1)
        except OSError:
            pass
    running = find_running(a.port)
    if running:  # already running: just bring its window up again
        open_window("http://127.0.0.1:%d/" % running, True)
        return
    a.app_mode, a.quit_on_close, a.no_browser = True, True, False
    want_tray = getattr(a, "tray", False)
    if want_tray:
        a.quit_on_close = False   # with a tray icon, closing the window keeps sharing; Quit is in the tray menu
    srv = setup_server(a)
    if want_tray and not start_tray():
        S.quit_on_close = True    # no tray possible: fall back to "closing the window stops sharing"
        threading.Thread(target=quit_watch, daemon=True).start()
    print("Offline Share started; PIN %s; %s" % (S.pin, ", ".join(base_url(ip) for ip in S.ips)))
    threading.Timer(0.6, open_window, [base_url("127.0.0.1"), True]).start()
    srv.serve_forever()


def cmd_find(a):
    found = {}

    def on_peer(d, ip):
        found[d["id"]] = (d.get("name", "?"), ip, d.get("port"), d.get("tls"))

    stop = threading.Event()
    t = threading.Thread(target=listen_for_peers, args=(on_peer, stop), daemon=True)
    t.start()
    print("Looking for nearby devices for %d seconds..." % a.seconds)
    time.sleep(a.seconds)
    stop.set()
    if not found:
        print("None found. Make sure the other laptop runs 'python share.py' and is on the same Wi-Fi or hotspot.")
    for name, ip, port, tls in found.values():
        print("  %-24s %s://%s:%s/" % (name, "https" if tls else "http", ip, port))


def wifi_escape(s):
    return re.sub(r'([\\;,:"])', r"\\\1", s)


def cmd_hotspot(a):
    ssid = a.ssid or "OfflineShare-%04d" % secrets.randbelow(10000)
    pw = a.password or "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10))
    system = platform.system()
    ip, ok = None, False
    print("\nCreating a Wi-Fi hotspot called %s ..." % ssid)
    if system == "Linux" and shutil.which("nmcli"):
        cmd = ["nmcli", "device", "wifi", "hotspot", "ssid", ssid, "password", pw]
        print("  $ " + " ".join(cmd))
        if not a.dry_run:
            r = subprocess.run(cmd, capture_output=True, text=True)
            ok = r.returncode == 0
            print("  " + (r.stdout or r.stderr).strip())
        ip = "10.42.0.1"
    elif system == "Windows":
        cmds = [["netsh", "wlan", "set", "hostednetwork", "mode=allow", "ssid=" + ssid, "key=" + pw],
                ["netsh", "wlan", "start", "hostednetwork"]]
        for c in cmds:
            print("  > " + " ".join(c))
            if not a.dry_run:
                r = subprocess.run(c, capture_output=True, text=True)
                ok = r.returncode == 0
                if not ok:
                    break
        ip = "192.168.137.1"
        if not ok and not a.dry_run:
            print("  This Wi-Fi adapter does not support the classic hotspot. Use the built-in one instead:")
            print("  Settings > Network & internet > Mobile hotspot > turn it on (note the name and password).")
    elif system == "Darwin":
        print("  macOS has no command for this. Open System Settings > General > Sharing > Internet Sharing,")
        print("  choose 'Wi-Fi' under 'To computers using', click Wi-Fi Options to set the name and password.")
        ip = "192.168.2.1"
    else:
        print("  Install NetworkManager (nmcli) or start a hotspot from your system settings.")
    if ok or a.dry_run:
        print("\n  Phones: scan this QR code to join the hotspot")
        print(qr.to_terminal(qr.make_qr("WIFI:T:WPA;S:%s;P:%s;;" % (wifi_escape(ssid), wifi_escape(pw)))))
        print("  Wi-Fi name: %s   Password: %s" % (ssid, pw))
    if ip:
        print("\n  Then run 'python share.py' here. The other devices open http://%s:8765/ (or scan the QR it shows)." % ip)
    print("  This hotspot does not need internet. Whether it works without any upstream connection depends on your")
    print("  Wi-Fi adapter and OS; if it does not, use a phone hotspot or a plain router with no internet plugged in.")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    p = argparse.ArgumentParser(prog="share.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd")

    def common(sp):
        sp.add_argument("--port", type=int, default=8765)
        sp.add_argument("--name", help="device name shown to others")
        sp.add_argument("--pin", help="use this PIN instead of a random one")
        sp.add_argument("--home", help="folder holding Received/ and Shared/ (default ~/OfflineShare)")
        sp.add_argument("--auto-accept", action="store_true", help="save incoming files without asking (anyone with the PIN)")
        sp.add_argument("--no-discovery", action="store_true", help="do not announce this device on the network")
        sp.add_argument("--no-mdns", action="store_true", help="do not answer to <name>.local")

    s = sub.add_parser("serve", help="start sharing in this terminal (default)")
    common(s)
    s.add_argument("--tls", action="store_true", help="encrypt with a self-signed certificate (needs openssl)")
    s.add_argument("--no-browser", action="store_true", help="do not open the browser")
    s.add_argument("--quit-on-close", action="store_true", help=argparse.SUPPRESS)
    ap = sub.add_parser("app", help="one-click mode: app-style window, no terminal; closing the window stops sharing")
    common(ap)
    ap.add_argument("--tray", action="store_true", help="keep running in the system tray when the window is closed (needs pystray + Pillow)")
    f = sub.add_parser("find", help="list nearby Offline Share devices")
    f.add_argument("--seconds", type=int, default=6)
    h = sub.add_parser("hotspot", help="start a Wi-Fi hotspot for when there is no router")
    h.add_argument("--ssid")
    h.add_argument("--password")
    h.add_argument("--dry-run", action="store_true", help="show what would be done without doing it")
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv and getattr(sys, "frozen", False):
        argv = ["app"]  # double-clicked .exe
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help"):
        argv = ["serve"] + argv
    a = p.parse_args(argv)
    {"serve": cmd_serve, "app": cmd_app, "find": cmd_find, "hotspot": cmd_hotspot}[a.cmd](a)


if __name__ == "__main__":
    main()
