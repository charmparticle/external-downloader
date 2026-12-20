# External Downloader for Firefox

Intercepts Firefox downloads, cancels them, and hands them to the download engine you pick: **curl**, **wget**, **aria2c** or **JDownloader 2**.

Firefox extensions can't run programs directly, so this has two parts:

| Part | What it does |
|---|---|
| `extension/` | Watches for new downloads, cancels them, and passes the URL, filename, referrer, User-Agent and (optionally) cookies to the native host |
| `native-host/` | A small Python script that Firefox launches through Native Messaging. It runs the chosen engine and reports progress and the result back |

## Requirements
- Firefox 102+
- Python 3
- At least one engine:
  - `curl`: built into macOS, Windows 10 1803+, and most Linux distros
  - `wget`: `brew install wget`, `apt install wget`, `winget install GNU.Wget2`
  - `aria2c`: `brew install aria2`, `apt install aria2`, `winget install aria2.aria2`
  - JDownloader 2, running, with Click'n'Load on (it is by default, on port 9666)

## Install

### 1. Native host
**macOS / Linux**
```bash
cd native-host
bash install_macos_linux.sh
```
**Windows** (no admin needed)
```powershell
cd native-host
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
```

### 2. Extension
- **Quick test:** open `about:debugging#/runtime/this-firefox`, click **Load Temporary Add-on**, and pick `extension/manifest.json` (or `external-downloader.xpi`). The add-on is removed when Firefox restarts.
- **Permanent:** release Firefox only installs signed add-ons. Sign it as an unlisted, self-distributed add-on, which AMO approves automatically:
  ```bash
  npm i -g web-ext
  cd extension
  web-ext sign --channel=unlisted --api-key=$AMO_JWT_ISSUER --api-secret=$AMO_JWT_SECRET
  ```
  You can also install the unsigned `.xpi` on Firefox Developer Edition, Nightly or ESR after setting `xpinstall.signatures.required = false` in `about:config`.
- **Fleet rollout:** use the `ExtensionSettings` enterprise policy pointing at the signed `.xpi`, and push the native host with the installer scripts.

### 3. Configure
Open the add-on's **Settings** page (`about:addons` → External Downloader → Preferences) and:
- pick the **download engine**
- set the **download folder** (for example `~/Downloads/curl` or `D:\Downloads`); leave it empty for `~/Downloads`. For JDownloader, leave it empty to use JDownloader's own folder
- optionally add **extra arguments** for curl, wget or aria2c. Each engine keeps its own, e.g. `--limit-rate 10M` for curl, `--limit-rate=10m` for wget, `--split=8 --max-connection-per-server=8` for aria2c
- for JDownloader, set the Click'n'Load port if you changed it, and whether links start right away or wait in LinkGrabber
- click **Test native host** to see which engines are installed (and whether JDownloader is running)

## Usage
- Every normal download now goes to the chosen engine. A notification tells you when it finishes or fails.
- **Switch engines** from the dropdown in the toolbar popup or on the Settings page. The switch applies to new downloads.
- **Toolbar badge:** shows the percentage when one download is running and the count when several are. It shows `OFF` when interception is turned off.
- **Toolbar popup:** lists current and recent downloads with a progress bar, size, speed and time left. It has **Cancel** for running downloads, **Show in folder** for finished ones, and the interception on/off switch. If the server doesn't send a file size, the bar slides back and forth instead of filling.
- **Right-click a link → "Download link with <engine>":** works even when interception is off.
- **JDownloader:** the link is sent to JDownloader and shows in the popup as "Sent to JDownloader". Progress, cancel and "Show in folder" happen in JDownloader itself.

## How each engine is run
The URL, `Referer`, `User-Agent` and `Cookie` never go on the command line, so session cookies don't appear in `ps` output. When Firefox gives a filename, existing files are never overwritten: new copies are saved as `name (1).ext`. When it gives none (the context-menu case), the engine picks a name from `Content-Disposition` or the URL. Cancel stops the process, and a failed or cancelled transfer leaves no partial file behind. Progress is sent to the add-on about every 0.4 seconds (aria2c: every second).

**curl**
```
curl --location --fail --show-error --retry 3 --retry-delay 2 --remote-time \
     --write-out %{filename_effective} --output <folder>/<name> [extra args] --config -
```
URL and headers are passed on stdin (`--config -`). Progress comes from curl's progress meter. Without a filename: `--output-dir <folder> --remote-name --remote-header-name`.

**wget**
```
wget --config=<temp file> --progress=dot --tries=3 --waitretry=2 \
     --output-document <folder>/<name> [extra args] --input-file -
```
Headers go in a temporary wgetrc readable only by you, deleted afterwards; the URL is passed on stdin. Without a filename: `--directory-prefix <folder> --content-disposition` (wget names repeats `name.ext.1`). Runs with `LC_ALL=C` so its messages can be parsed.

**aria2c**
```
aria2c --enable-color=false --summary-interval=1 --console-log-level=error --file-allocation=none \
       --max-tries=3 --retry-wait=2 --remote-time=true [extra args] --input-file=-
```
The URL, folder, filename and headers are passed on stdin as an aria2 input file. Without a filename, aria2c names repeats `name.1.ext`. On failure the `.aria2` control file is removed along with the partial file.

**JDownloader 2**
The link, referrer, cookies, filename and (if set) folder are posted to JDownloader's Click'n'Load FlashGot endpoint at `http://127.0.0.1:<port>/flashgot`. The first time, JDownloader may ask whether to allow the request. Downloads that need a POST request or other things only the browser has may fail in JDownloader, same as with the other engines.

## Limitations
- `blob:` and `data:` URLs exist only inside the browser, so no external engine can fetch them. Firefox handles those downloads as usual.
- Downloads that need a POST request (some form-submit exports) are re-sent as GET and may fail.
- Downloads behind HTTP auth prompts or client certificates need extra args such as curl's `--user` or `--cert`.
- Firefox starts the download for a moment before it's cancelled, so you may briefly see it in the downloads panel.
- If the native host can't be reached, the chosen engine isn't installed, or JDownloader isn't running, the extension gives the download back to Firefox so it isn't lost.
- Progress parsing is tested with curl 7.81, GNU Wget 1.21 and aria2 1.36. Some distros ship Wget2 as `wget`, which prints progress differently. Downloads still work with it, but the bar slides back and forth instead of filling.

## Uninstall
Remove the add-on, then run `native-host/uninstall_macos_linux.sh` or `uninstall_windows.ps1`.
