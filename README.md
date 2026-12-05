# Video Harbor

Video Harbor discovers videos playing in Chrome and hands selected downloads to a native macOS queue. The local development build lives in `build/Video Harbor.app`. It includes yt-dlp and FFmpeg. Direct HTTP transfers use Python's standard library.

## Technology stack

| Component | Technology and role |
| --- | --- |
| Chrome extension | Manifest V3, JavaScript, HTML, and CSS. A content script reads media elements, and a service worker observes response headers through `chrome.webRequest`. [Extension code](extension/) |
| Browser-to-Mac bridge | Chrome Native Messaging sends a length-prefixed JSON message over standard input and output to a registered Python 3 helper. The host manifest restricts access to the Video Harbor extension ID. [Registration script](scripts/register-chrome.py) |
| macOS interface | Swift and SwiftUI render the download queue. AppKit provides the destination picker and Finder integration. [App code](mac/VideoHarbor.swift) |
| Queue and transfer worker | SQLite stores jobs, progress, and the destination preference. The app and the Python worker both use the same local database. Python's `urllib.request` handles direct HTTP downloads. [Schema](mac/schema.sql) · [Worker](mac/engine.py) |
| Adaptive streaming | yt-dlp selects and downloads HLS or MPEG-DASH tracks. FFmpeg merges or remuxes those tracks into an MKV file with the original codecs. [Stream handler](mac/engine.py#L146) |
| Local build | A Bash script uses `swiftc` to compile the Mac app, packages the worker and media tools, and signs the bundle locally with `codesign`. [Build script](scripts/build.sh) |

## How a download works

1. **Discover the source.** The extension checks player URLs and HTTP response metadata for direct media, HLS playlists (`.m3u8`), and DASH manifests (`.mpd`). It uses [the shared format registry](extension/formats.json) for direct formats and keeps a deduplicated list for each browser tab. The popup shows a media title and format. For direct video, it adds the player’s intrinsic dimensions when available. For HLS and DASH, opening the popup reads the discovered manifests and lists their advertised heights. Hover over the quality list for exact dimensions. **Playing** identifies a source matched to an active player. Paused players can still provide resolution metadata. An unmatched blob player can still show available qualities on its detected manifest. It uses the player label when available, then a readable filename or the page title.
2. **Queue the selection.** Clicking **Download** sends the URL, source type, title, request ID, and quality preference to the native helper. The helper validates the request, saves the job in SQLite, and asks macOS to open the app. Repeating the same request ID and quality reuses the existing job.
3. **Transfer on the Mac.** The SwiftUI app starts one Python scheduler. It claims the oldest eligible jobs and runs them in isolated transfer processes. Direct downloads stream bytes to disk and keep their original container. For HLS and DASH, yt-dlp applies the selected height ceiling and FFmpeg assembles the selected tracks. Chrome can close once the job is queued.
4. **Publish the file.** The worker stages the transfer in a hidden folder at the selected destination and publishes the finished file under a collision-safe name. The Mac app polls SQLite for status and progress, then offers **Show in Finder** when the job completes.

## Start using the local build

1. In Chrome, open `chrome://extensions`, enable **Developer mode**, choose **Load unpacked**, and select the project's `extension` folder.
2. Open a page and start playing a video. For a page that was already playing before installation, reload it. Open **Video Harbor** in Chrome. Playing sources appear first. For HLS and DASH, choose **Best available** or a maximum resolution on the source row, then click **Download**. The row confirms when the Mac queue accepts the request. Prefer the master playlist when both master and rendition URLs appear.
3. Open **Video Harbor** on the Mac to view **In progress**, **Waiting**, **Needs attention**, and **History**. After the queue accepts your job, you can close Chrome. Use **Show in Finder** to locate a completed file and **Video Harbor → Settings** to choose where future downloads go.

For direct media, Chrome combines an observed redirect chain into one row and sends its entry URL to the Mac. Newly queued downloads carry the referrer observed at each step, with the query and fragment removed. The worker uses it only on a matching entry, intermediate, or delivery endpoint. **More → Compare requests** shows the hosts and HTTP statuses on both paths and whether their delivery URLs match. After a plain Mac GET is rejected, it can check the observed referrers or test `Range: bytes=0-` for a 404 if Chrome used a range. Query values stay out of redacted diagnostics. Downloads and probes use no browser cookies or authorization headers.

Open **More → Source Details** in Chrome to see the player source, the URL sent to the Mac, and any observed requests in order. In the Mac queue, **More → Download Details** lists the submitted URL and the actual HTTP requests for each direct download attempt, including retries. Both views have **Copy Diagnostics** and redact query strings. Earlier jobs and HLS/DASH jobs show the submitted URL on the Mac. Request history is recorded for direct downloads started with this build.

In the Mac details view, **Request cURL** shows a copyable command for each direct HTTP request, in redirect order. Commands include the full URL and the application’s request headers, including the scoped referrer and resume headers when sent. They are stored with the queue entry and can contain temporary access tokens. **Copy Diagnostics** remains redacted. Proxy credentials are excluded and the commands do not reproduce transport or proxy settings. Older request traces have no cURL commands.

The bridge is registered per Chrome user installation. After moving the project, or on a new Mac, run `scripts/register-chrome.py` again. The app and bridge use the Python 3 supplied with Xcode Command Line Tools. The build targets macOS 13 or newer and the architecture of the build Mac.

## Manage downloads on the Mac

- Press **⌘N** or click **Add URL…**, paste a direct media or manifest link, and select **Check URL**. Choose the stream quality if offered, set an optional base name or output folder, then click **Add to Queue**. Video Harbor reveals the new job and adds the file extension during publication.
- Press **⌘F** to search titles and finished filenames. Combine search with the section filter. In the list, use **⌘-click**, **Shift-click**, or **⌘A** to select visible jobs. Each bulk action displays the number of eligible entries. Removing unfinished entries prompts once and retains files.
- In **Settings**, enable completion or failure notifications independently. Both start off. macOS asks for notification permission on first use. Use **Show in Finder** on a completion notification or **Open Queue** on a failure.

## Video coverage

For an HLS or DASH source in Chrome, expand **Output and tracks**. Choose **Find available tracks** to ask the Mac helper for the stream’s advertised audio and subtitle languages. The same controls appear in **Add URL** after checking a stream. Select one audio language and optionally one subtitle language. Defaults are the source’s preferred audio, no subtitles, and MKV.

**MP4 when compatible** copies the selected tracks into MP4 when the muxer accepts them. If a track requires another container, the job publishes MKV and explains the choice in the queue. A direct download retains its original bytes. In Chrome, a rendition linked to exactly one detected HLS master appears under **Renditions**. Duration appears when the player or a finite manifest supplies it.

| Fixture | Discovery | Transfer | Offline verification |
| --- | --- | --- | --- |
| Direct media | MIME and filename registry, player dimensions | Original container and bytes | MP4, WebM, MOV, MKV, AVI, FLV, MPEG-TS, 3GP, WMV, MPEG |
| On-demand HLS | Master and rendition resolutions, exact-URL grouping | Height ceiling, separate audio, PNG-wrapped segment recovery | Audio and video decode, duration and dimensions checked |
| Fragmented MP4 HLS with alternative audio and WebVTT | Native probe finds two audio and two subtitle languages | Selected tracks from initialization fragments, media segments and subtitle playlist | Selected audio tone and subtitle text checked, MP4 and MKV outputs decoded |
| Static DASH | Manifest representation heights and declared duration | Separate video and audio | Both tracks decoded |
| Static multi-period DASH | MPD recognized as DASH, worker reads period timing | Contiguous periods with compatible track layouts are assembled separately and joined | Two four-second periods produce eight seconds, including the distinct picture in period two |

The quality selector gives a maximum height for adaptive streams. **Best available** removes the ceiling. Direct files already have a fixed quality. Offline playback depends on the player's codec support. The engine works with observable, accessible HTTP(S) sources. Browser-local blobs require an observable underlying source. DRM, login-bound media, and live recording are outside the tested scope.

The extension requests access to HTTP(S) sites to discover cross-origin video traffic. Chrome's site-access settings control where it can run. Local queue records contain the selected media URL, including any signed query parameters. The browser sends the selected URL to the local helper for download, track discovery, or a requested diagnostic.

## Simultaneous downloads

Use **Video Harbor → Settings → Simultaneous downloads** to choose 1–4 active jobs. The default is 2. Increasing the limit admits queued jobs immediately on the next scheduling pass. Decreasing it lets existing jobs finish before new ones start. The app saves the setting across launches.

Up to two jobs can run per hostname submitted by Chrome. Jobs keep their slot through assembly, validation, and publication. FFmpeg assembles one output at a time while other jobs can continue fetching media. Pause, cancel, retry, and removal apply to the selected job.

## Queue recovery

Jobs persist in SQLite under `~/Library/Application Support/Video Harbor`. Direct downloads resume partial bytes when the server supports ranges and confirms the same strong ETag. Other direct downloads restart. For a finite HLS media playlist with plain MPEG-TS segments and default track settings, the worker checkpoints complete segments. On recovery it checks the playlist identity, local bytes, and each segment’s strong HTTP validator. Changed or unverifiable segments download again. Master playlists, fragmented MP4, wrapped media, DASH, and custom track selections use the existing stream assembly path. The queue reports when data was reused or restarted.

Temporary network failures can trigger up to three worker retries after 1, 2, and 4 seconds. Short numeric server retry delays take precedence. Pause, cancel, and removal remain available while waiting. A denied or expired link requires a fresh source from the original page. For a missing rendition, select Best available and default audio. Disk-space and verification errors include a recovery action.

 The app stages partial files in the destination and publishes the completed output under a collision-safe name. Each active row shows its transfer stage. Known totals show a progress bar and percentage. Unknown totals use an activity indicator, or a fragment count when available. An approximate byte total is marked with `~`. For separate audio and video, the bar, speed, and ETA describe the current track. Speed and ETA disappear after five seconds without a fresh sample. Direct transfers use a five-second rate window and begin showing speed after at least one second of observations. Assembly and verification have separate indicators. Completed rows show the published file size.

Open a download’s **More** menu and choose **Remove from List** to remove its queue entry. For unfinished jobs, the app asks you to confirm that the transfer should stop. Removal keeps completed and partial files on disk. Use **Cancel** to clear temporary download data.

To clear the queue, set **Filter** to **All**, clear the search field, and choose **Select All → Remove from List**. With a filter or search applied, **Select All Results** selects only matching entries. Bulk removal asks for confirmation and keeps the files on disk.

## Rebuild and test

Install Xcode Command Line Tools and provide working macOS executables for yt-dlp and FFmpeg, either on PATH or under `build/tools/`. For a fresh development setup with Homebrew, use `brew install yt-dlp ffmpeg`. Homebrew executables can depend on the local Homebrew installation. Keep those dependencies installed.

```sh
scripts/build.sh
scripts/register-chrome.py
node tests/formats.cjs
python3 tests/dependability.py
python3 tests/recovery.py
python3 tests/progress.py
python3 tests/assembly.py
python3 tests/concurrency.py
python3 tests/smoke.py
python3 tests/manual_url.py
python3 tests/stream_choices.py
```

For browser integration, run `node tests/handoff.cjs "/path/to/Google Chrome for Testing"` with the browser executable path. It uses a temporary Chrome profile, native host registration, signed copy of the app, and isolated queue. It checks a missing bridge, a redirected MP4 with 404 and range diagnostics, MP4, HLS and DASH handoff, and duplicate submission. It then closes the browser and decodes the results.

The smoke test generates small media fixtures, serves them over loopback, runs the packaged worker against an isolated queue, and decodes both tracks of every output. It requires local socket access. The development bundle prepared on Apple silicon uses yt-dlp 2026.11.23 and FFmpeg 7.1 from the imageio-ffmpeg 0.6.0 arm64 wheel. The bundle is locally signed. Public distribution and notarization are future work.

## Extend format support

For another direct container, add its extensions and MIME types to `extension/formats.json`, rebuild the app, and reload the extension. Both discovery and native validation use this registry. Add a representative fixture to the smoke test. For a new streaming protocol, add a detector in `extension/formats.js`, implement or select a transfer handler in `mac/engine.py`, and test audio/video assembly and interruption behavior. Requirements and decisions are tracked in [DESIGN.md](DESIGN.md).

Video Harbor detects PNG-wrapped MPEG-TS payloads in HLS downloads and validates stream output before marking the job complete. The incident and recovery are documented in [BUG-001](DESIGN.md#bug-001--a-multi-gigabyte-hls-download-played-as-a-37-second-image).
