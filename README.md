# Offline Share

Move files between laptops and phones with **no internet, no USB cable, no pendrive**.
Pure Python standard library: nothing to install, no accounts, no ads, no tracking.

## One-click start (no terminal)

- **With Python installed:** double-click `Start OfflineShare.bat` (Windows) or `OfflineShare.pyw`. An Offline Share
  window opens (it uses Edge, Chrome or Brave in "app" style: no tabs, no address bar). **Closing the window stops
  sharing**, unless a transfer is still running; then it waits until the transfer has been idle for about 30 seconds.
- **Without Python (a real `.exe`):** on one Windows PC that has Python and internet, double-click `build_windows.bat`.
  It makes `dist\OfflineShare.exe`: one file you can copy to any Windows PC and double-click. On macOS/Linux use
  `build_unix.sh`. Internet is needed only for that one-time build, never for using the app.
- Double-clicking it again while it is running just brings the window back.
- If no Edge/Chrome/Brave is found it opens your default browser instead. Set `OFFLINESHARE_BROWSER` to a browser's
  full path to choose one yourself.
- A log for troubleshooting is kept in `~/.offlineshare/app.log`.

## Accept or reject incoming files

When another device wants to send files, **you are asked first**. The Offline Share window shows
"Ravi (192.168.43.5) wants to send 3 files, 12 MB" with **Accept**, **Reject** and **Always accept from this device**.
Nothing is saved until you accept, and only the files you were told about can be sent. The sender sees
"Waiting for the laptop owner to accept..." and can cancel; a request nobody answers expires after 5 minutes.
If your window is closed when a request arrives, it is opened for you. "Always accept" lasts until you stop the program.
To skip the question entirely (for example on a private hotspot), start with `--auto-accept`.

## What's new in this version

- **Live progress.** The sender sees speed and time left per file. The laptop has a "Receiving now" panel,
  a pop-up and window-title tick (plus an optional sound and desktop notification) when files arrive,
  an **Open folder** button, and shows free disk space.
- **Big files (1-5 GB).** Files go up in 8 MB pieces, several at once (3 by default; add `?streams=1..8` to the
  page address or set `localStorage.os_streams` to change it). A dropped connection loses at most the piece in flight,
  and resuming works even after the program is restarted. The laptop refuses a send that does not fit on the disk
  (it keeps a 100 MB margin) and removes abandoned half-files after 3 days. Browsers can also resume interrupted downloads.
- **Easier connecting.** The page also shows a `http://<name>.local:8765/` address (laptops; Android Chrome mostly cannot
  use it; disable with `--no-mdns`). **Can't connect?** opens a step-by-step help list, and a hint appears if nobody
  connected after a minute. The QR code remains the main way.
- **Installer.** `installer.iss` (Inno Setup) makes `installer\OfflineShare-Setup.exe` with shortcuts and firewall rules
  (Private and Public). `build_windows.bat` builds it automatically if Inno Setup 6 is installed.
  Set `SIGN_CMD` (your `signtool sign ...` command) before building to sign both files.
  `python share.py app --tray` keeps running in the system tray after the window is closed
  (needs `pip install pystray pillow`; without them it falls back to "closing the window stops sharing").

## Quick start (terminal)

On the laptop that has (or will receive) the files:

```
python share.py
```

It prints a QR code, an address such as `http://192.168.1.5:8765/`, and a 6-digit PIN.

- **Phone:** scan the QR code with the normal camera app. You are in, PIN included.
- **Another laptop (no camera):** open the printed address in any browser and type the PIN.
- Drag files or folders into the page to send them. Files you put in `~/OfflineShare/Shared`
  appear as downloads on the other device. Anything sent to you lands in `~/OfflineShare/Received`.

The other device needs **only a browser**. Nothing is installed there.

**Each run starts clean.** Files are saved to disk as soon as they finish, and stay there, but the page only
lists files sent or received during the current run. Earlier files are not shown or downloadable again
(find them in the `Received` and `Shared` folders). Files you add to `Shared` after starting do appear.

## How it covers your six points

| # | Idea | What is built |
|---|------|---------------|
| 1 | Works with no shared network | `python share.py hotspot` creates a Wi-Fi hotspot (Linux via `nmcli`, Windows via `netsh`; macOS gets step-by-step instructions) and prints a QR code for phones to join it |
| 2 | Zero install on the receiver | Receiver uses a browser page served by the sender. Works on phones, tablets and any laptop |
| 3 | Locked-down networks | Many Wi-Fi networks stop devices talking to each other. The hotspot (or a cable, or a phone hotspot) bypasses that. See limits below |
| 4 | Niche audience | Tiny (about 100 KB of code, no dependencies), Hindi/English switch in the page, light and dark theme, no dependencies. Python 3.7+ should be enough, which covers old machines |
| 5 | Extra features | Resumable chunked uploads, whole-folder send, drop box (several phones send to one laptop, each in its own named folder), shared text/clipboard, download all as ZIP, nearby-device list |
| 6 | Trust and privacy | No accounts, no cloud, no analytics. PIN required, 5 wrong tries locks out that device for 30 s. Optional encryption with `--tls` |

## Other commands

```
python share.py app              # one-click mode from a terminal (window closes = sharing stops)
python share.py --auto-accept    # save incoming files without asking
python share.py --tls            # encrypt transfers (browser shows a one-time certificate warning)
python share.py find             # list other Offline Share devices on the network
python share.py hotspot          # make a Wi-Fi hotspot when there is no router
python share.py --pin 4321 --port 9000 --home D:\Transfer --name "Shop PC"
```

## Honest limits (please read)

- **Tested automatically:** server logic, PIN and lockout, accept/reject (reject, accept, wrong file, wrong device,
  cancel, timeout, always-accept), resume after a dropped connection, byte-exact transfers (plain and TLS),
  path-traversal attempts, Range downloads, ZIP, discovery between two instances, clean sessions, the page in a
  real browser (desktop and phone-sized, English and Hindi), and the one-click launch with a Chromium browser.
- **Confirmed by hand:** one real Windows laptop and one phone, over a hotspot, before the one-click and
  accept/reject features were added.
- **Measured here (Linux, loopback):** 1 GB through a real browser and 3 GB in parallel pieces arrived byte-identical;
  the server used about 30-40 MB of RAM. Loopback is not Wi-Fi: on real Wi-Fi the radio is the limit, so extra
  parallel pieces mainly help resilience, not speed. Compare `?streams=1` and `?streams=3` on your own Wi-Fi.
- **Not tested:** the installer (`installer.iss`), the tray icon, signing, the `.exe` itself (it can only be built on Windows; the build scripts are untested), the app
  window on real Windows/macOS, the hotspot command on real adapters, and Python versions older than 3.13.
- **`.local` names** only work where the network passes multicast, which restricted Wi-Fi usually blocks too.
  They do not fix client isolation; the phone-hotspot route does.
- **The `.exe` is unsigned unless you sign it:** Windows SmartScreen may say "Windows protected your PC" (choose More info > Run anyway),
  and some antivirus programs distrust any PyInstaller one-file app. Signing it needs a paid certificate.
- **Hotspot caveats:** needs a Wi-Fi adapter that supports it. Windows' old `hostednetwork` is removed on
  many newer adapters; if it fails, the command tells you to use Settings > Mobile hotspot instead.
  Phones will warn "no internet" on a hotspot like this; choose to stay connected.
- **Network isolation:** if the router blocks device-to-device traffic ("client isolation"), nothing
  that talks over that router can work. Use the hotspot, or Ethernet cable between the two laptops.
- **Without `--tls`, traffic is not encrypted.** Fine at home or on your own hotspot; use `--tls` on
  shared Wi-Fi. The PIN stops casual access but is not a substitute for encryption.
- **Phone side is a web page, not an app.** Phones can send and download while the page is open. The
  phone cannot host. Big transfers on a phone should keep the screen on.
- **Firewalls:** the first run may trigger a firewall prompt (Windows/macOS). On Windows, tick **both
  Private and Public**: a hotspot your laptop creates is often classed as "Public", and if only Private
  is allowed the phone will not be able to connect. Discovery uses UDP port 53318 and the page uses TCP 8765.
- **Laptop on a LAN and also running a hotspot:** the laptop then has two addresses. Phones joined to the
  hotspot must use the hotspot address (usually `192.168.137.1` on Windows). The program lists every address
  with its own QR code and puts the hotspot one first; the web page lets you tap an address to switch the QR code.
  Other computers on the same LAN can also reach the LAN address (they still need the PIN), so use `--tls` on a shared LAN.

## Files

- `share.py` server, approvals, discovery, hotspot helper, one-click mode
- `index.html` the web page both devices use (also the app window)
- `qr.py` built-in QR code generator (checked against OpenCV's decoder)
- `Start OfflineShare.bat`, `OfflineShare.pyw` double-click launchers (need Python)
- `launch.py`, `build_windows.bat`, `build_unix.sh` build the one-file app; `installer.iss` makes the Windows installer

## Next steps worth doing

1. Build the `.exe` and installer on Windows and try them on a second, clean PC with no Python.
2. Send a 2-3 GB file from the Android phone over your real Wi-Fi, with `?streams=1` and then `?streams=3`.
3. Decide about signing (a paid certificate or signing service) only if friends are put off by the SmartScreen warning.
