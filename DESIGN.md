# Browser media downloads for macOS

Design discussion opened 2026-12-01. The implementation record below supersedes the original proposal where indicated. The two product requirements below come from the request. Browser choice, format coverage, output, and implementation choices are proposals pending validation.

## Implementation record · 2026-12-01

The [README](README.md#technology-stack) documents the technologies and browser-to-Mac download flow in the working build.

### Queue and extension polish · 2026-12-02

- Chrome rows show a media label and format. Metadata reported after initial network discovery updates the matching entry in place. The popup sends the original source URL and keeps the existing output naming behavior.
- **Remove from List** applies to any queue entry. Unfinished entries transition through a persistent `Removing` state so the worker can stop a transfer before deleting its row. The worker handles pending removals after restart. Completed files and staged data are kept, and **Cancel** retains its existing cleanup behavior.

The user prioritized video coverage and future format expansion. Video Harbor now has a Chrome MV3 extension, Native Messaging bridge, SwiftUI Mac app, and SQLite-backed worker. The bridge persists a selection before acknowledging it. The app starts the worker, and queued transfers can finish after Chrome closes.

| Requirement | Implemented and verified | Remaining validation |
| --- | --- | --- |
| R1 · Discovery | Request headers and player source URLs feed a shared format registry. Unit checks cover direct extensions, MIME-only URLs, playlists, and fragment rejection. | Real-site player behavior and interactive Chrome installation. The popup can show both master and child playlists. |
| R2 · Native management | Launched the Apple silicon build on macOS 26, confirmed its queue initialized, and registered the Chrome bridge. The executable targets macOS 13+. Verified native message framing, durable enqueue, idempotent retry, independent queue execution, and collision-safe output names. | Interactive Chrome-to-app handoff and older macOS releases. |
| R3 · Media coverage | Direct MP4, WebM, MOV, MKV, FLV, MPEG-TS, 3GP, AVI, WMV, and MPEG fixtures passed byte comparison and audio/video decoding. Two-rendition HLS with separate audio and static DASH both produced decodable MKV files. Best quality selected the 540p HLS rendition and a 480p ceiling selected the available 180p rendition. | Additional codecs, CDN behaviors, and long-form A/V sync on representative sites. |
| R4 · Recovery | Implemented pause, resume, cancel, retry, destination selection, and Finder reveal. Tested conditional range recovery, changed-resource restart, pause state, and cancellation cleanup. | Streams currently restart from the manifest after interruption. Durable segment checkpoints remain open. |
| R5 · User feedback | Implemented queue states, HTTP errors, setup feedback, quality mismatch, and a stream assembly error. | Some unsupported, protected, and expired manifests share an error message. |

**Implementation decisions.** Direct transfer uses Python HTTP streaming with validated range requests. The app delegates adaptive stream handling to yt-dlp and FFmpeg. This brings DASH into the first build and supports separate audio/video renditions. Stream output uses Matroska to accommodate diverse codecs. Direct source bytes retain the detected container. The extension requests HTTP(S) host permissions at installation for media-CDN visibility. The user controls site access in Chrome.

**Next coverage decisions.** Use representative videos to prioritize codecs and new delivery protocols separately. A direct container usually needs a registry entry and fixture. A new streaming protocol may also need a manifest reader, track selection, and recovery semantics. Safari integration, live capture, authenticated sessions, standalone distribution, and segment-level resume remain open.

## Problem statement

A person watching or listening to media in a browser should be able to select an available version and save it for offline use, even when the player has no download button and delivers the program as a sequence of short files. After the user starts a download, a macOS app should own it, show its progress, recover from interruptions where the source allows, and reveal the finished media in Finder.

IDM provides the reference experience for browser discovery and resumable transfers. Its broader feature set includes download acceleration and scheduling. The requested workflow gives us a practical first milestone before pursuing wider parity. [IDM product overview](https://www.internetdownloadmanager.com/)

## Requirements tracker

| ID | Requirement | Status | Acceptance check |
| --- | --- | --- | --- |
| R1 | Discover media on a page, including segmented playback without a download link. | Requested | Start playback on a test page with two videos. The extension lists each supported item once under the correct tab and clears stale items on navigation. |
| R2 | Manage downloads in a macOS app. | Requested | Send a selection, close the browser after acknowledgment, and watch the app complete the job and reveal the output. |
| R3 | Offer direct HTTP(S) audio/video and unencrypted on-demand HTTP Live Streaming (HLS) in the first release. | Proposed | Save a direct audio file and an HLS video with a chosen rendition and its associated audio. Verify offline playback, seeking, duration, and audio sync. |
| R4 | Provide a persistent queue with pause, resume, cancel, retry, destination selection, and progress. | Proposed | Interrupt a transfer, relaunch the app, and resume verified work. Canceling cleans up partial data. Unknown totals show bytes received or completed segments. |
| R5 | Explain missing permissions, unavailable sources, expired links, protected streams, and incomplete installations. | Proposed | For each condition show a specific status and a recovery action where one exists. A partial file never appears as a successful download. |

## Recommended design

1. **Discover in the extension.** Start with Chrome Manifest V3. Combine media-element metadata with passive request observation on sites the user enables. Detect likely playlists by content type as well as URL. A player using a browser-local `blob:` URL can still load an identifiable network playlist. Group candidates by tab, frame, and navigation, collapse segment requests under their playlist, and show title and available quality when known. Detection needs host permission for both the request origin and its initiator, which may include a separate media CDN. [Chrome webRequest API](https://developer.chrome.com/docs/extensions/reference/api/webRequest)
2. **Hand off once.** On selection, send a versioned job descriptor with a request ID, source URL, title, and track preferences through Chrome Native Messaging. A registered helper restricted to the extension ID forwards the request to the app. Acknowledge only after the app has durably queued it. Retrying the same request ID returns the existing job. Keep transfers independent of the browser and helper lifetimes. [Chrome Native Messaging](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging)
3. **Download in the app.** Use SwiftUI for the queue, SQLite for job state, and URLSession for HTTP transfers. For direct files, resume from a byte offset only after confirming the server honored the range and the resource still matches its saved validator. Restart cleanly if either check fails. For HLS, resolve the chosen variant and audio group, fetch initialization data and media segments, and checkpoint completed pieces per track. Bound concurrent requests and back off on transient failures. [HLS playlist and segment semantics](https://www.rfc-editor.org/rfc/rfc8216)
4. **Produce the offline file.** Stage downloads in a temporary directory. For compatible streams, use a remuxer such as FFmpeg to package existing audio and video into MP4 without re-encoding. Check output tracks and duration before moving the result into the selected folder under a collision-safe name. Report incompatible codecs or unsupported playlist features explicitly. [FFmpeg stream copy](https://ffmpeg.org/ffmpeg.html#Streamcopy)

### Feasibility boundaries

- A downloadable source must be identifiable, accessible to the app, and supported by its engine. Playback alone gives no guarantee of these conditions. The first release should support public URLs and signed URLs valid for the transfer. Redact URL credentials and query tokens from logs.
- A login-dependent stream can play in the browser while the same URL fails in the desktop app. On expiry, prompt the user to reopen the page and select the source again. Reuse partial data only when the app can verify the source and track identity. Authenticated-site support needs a separate design for narrowly scoped credentials.
- Begin with finite, unencrypted HLS playlists. Detect and explain encrypted or DRM-protected inputs. Live capture needs start/stop controls and a policy for segments that leave the live window. DASH needs a separate manifest reader and track-selection tests. Track both as expansion decisions.

## Approaches discussed

| Approach | When it fits | Trade-off |
| --- | --- | --- |
| Extension discovery plus native transfer | Recommended for a persistent Mac queue and independent offline files. | Requires a native helper and a source the app can access. |
| Browser fetch plus desktop handoff of media bytes | Worth evaluating if browser-bound sessions become a launch requirement. | Depends on browser lifetime and adds chunk buffering, backpressure, and recovery across two processes. |
| Apple-managed offline HLS storage | Evaluate if playback inside the Mac app is sufficient. | Changes the output contract from a portable file to an app-managed offline asset. [Apple offline playback and storage](https://developer.apple.com/documentation/avfoundation/offline-playback-and-storage) |

## Validation and decision log

| Date | Decision or question | Current position | What resolves it |
| --- | --- | --- | --- |
| 2026-12-01 | Which browser ships first? | Propose Chrome. Safari is a separate integration milestone. | Confirm the intended users' primary browser before building the bridge. |
| 2026-12-01 | What counts as a finished download? | Propose a Finder-visible file. | Confirm whether users need playback in other apps. Test representative codecs and review remuxer packaging before committing. |
| 2026-12-01 | Which sites and media types define launch coverage? | Direct files and on-demand HLS are the proposed baseline. | Collect representative authorized examples, including a cross-origin player. Record discovery, transfer, and playback results separately for each. |
| 2026-12-01 | Which Mac configurations must work? | Minimum macOS version, processor support, and distribution channel are open. | Test helper registration and app launch from a clean install on the oldest supported configuration. |
| 2026-12-01 | How far should IDM parity extend? | Defer scheduling, general browser download interception, and multi-connection acceleration until the core workflow is proven. | Prioritize individually after the first end-to-end demo. |

The first prototype should save one direct file and one two-quality HLS presentation with separate audio from a controlled test page. Close the browser after handoff, interrupt the network, relaunch the Mac app, and play the resulting file offline. Record observed results against R1–R5 here before expanding browser or site coverage.

## BUG-001 · A multi-gigabyte HLS download played as a 37-second image

**Observed.** Video Harbor marked a 2,172,585,807-byte MKV complete. Its declared video track was a 1×1 PNG at 25 fps with a duration of 37.20 seconds. The selected quality was Best available.

**Cause.** The HLS transport-stream segments carried PNG prefixes. During assembly the media tools interpreted the concatenation as images and assigned image-frame timestamps. The native worker accepted the nonempty MKV after the downloader exited successfully.

**Proposed fix and implementation.** Retain the selected HLS inputs through validation. If an input starts with a PNG, parse its chunks through IEND, check CRCs, and verify 188-byte MPEG-TS packet alignment and sync bytes before stripping wrappers. Remux the selected tracks with stream copy. Before publication, check the output video dimensions and duration. When the extractor supplies an expected duration, reject a discrepancy exceeding the larger of two seconds or two percent. Malformed wrappers fail the job. Staging retained for HLS increases temporary disk use until publication.

**Recovery.** Extracting the misidentified track's packet data from the existing MKV recovered 929 transport payloads. The repaired MKV contains H.264 video at 1280×720 and 29.97 fps, stereo AAC audio, and a duration of 2:34:52.83. Audio and video decoded at the beginning, midpoint, and end. The original file was preserved.

**Regression coverage.** The packaged-worker smoke suite generates a local HLS playlist with a PNG prepended to each audio/video transport segment. It checks output duration and resolution and decodes both tracks. Ordinary HLS, DASH, and direct-file fixtures run alongside it.

## Concurrent downloads · 2026-12-03

The Mac app stores the simultaneous-download limit in the existing SQLite preferences table. The default is two jobs, adjustable from one to four, with at most two jobs per submitted source hostname. One scheduler owns the worker lock and claims the oldest eligible jobs. Each claim occupies a slot until its supervised task finishes. A bounded thread pool supervises separate transfer process groups so stopping a blocked network read or media tool affects only that job.

The guard for each group inherits the scheduler lock and monitors a pipe. On scheduler death, pipe closure triggers group shutdown. The next scheduler can recover claims after the guards release their locks. Queue controls wait for group shutdown before cleaning up files or releasing a slot. A staging receipt allows the worker to finish a publication interrupted between creating the output hard link and committing the queue update.

Both yt-dlp and HLS recovery use the same FFmpeg launcher for assembly. It acquires a filesystem lock before executing FFmpeg and holds it until process exit. Tests exercised cancellation while waiting for this lock, abrupt restart with two blocked groups, recovery of interrupted publication, and overlapping jobs with identical output names.

### Local benchmark

Four 1 MiB direct downloads used a loopback HTTP server sending 32 KiB every 25 ms per connection. The mixed case alternated two source hostname spellings for the same server. Peak staging is the sampled logical file size across staging directories. The cancellation column measures a companion slow transfer from the SQLite cancel request to the Canceled state. Each cell reports a single run on the development Mac.

| Hostnames | Limit | Queue time | Peak staged bytes | Cancel latency |
| --- | ---: | ---: | ---: | ---: |
| One | 1 | 4.78 s | 1,048,588 | 175 ms |
| One | 2 | 2.38 s | 2,031,640 | 150 ms |
| One | 4 | 2.34 s | 2,064,408 | 151 ms |
| Two | 1 | 4.80 s | 1,048,628 | 194 ms |
| Two | 2 | 2.25 s | 2,031,640 | 194 ms |
| Two | 4 | 1.01 s | 4,030,512 | 196 ms |

The server observed peak concurrency of 1, 2, and 2 with one hostname and 1, 2, and 4 with two. Instrumented media tools observed one assembly at a time across ordinary and recovered streams. Real-world throughput depends on origin limits, available bandwidth, and disk performance.

## Per-job transfer progress

A companion SQLite table holds the display stage, current track, fragment counts, estimate flag, sample timestamp, speed, and transfer ETA. Applying the shared schema creates the table for existing queues. The UI joins it to job history and refreshes every 0.8 seconds. A new claim resets transient measurements, and leaving the downloading state clears live rates.

Direct transfers sample newly received bytes over five seconds. HLS and DASH use newline-delimited yt-dlp progress events, with exact byte totals preferred over estimates and fragment counts available when byte totals are unknown. The FFmpeg launcher reports waiting and assembly at the actual lock boundary. The worker reports verification and publication separately. Final file size comes from the published output.

## Extension video resolution

Player metadata and resize events supply intrinsic dimensions for the selected source URL. The service worker associates each observation with its player and updates the existing per-tab entry. On popup open, the extension reads discovered manifests asynchronously, caches preview results with their entry IDs, and discards late results for entries removed by navigation. HLS master variants can supply dimensions for a separately discovered child playlist. DASH representations inherit dimensions from their video adaptation set. Failed previews leave the existing download action available.

## Queue and popup UX refresh

The popup ranks sources matched to playing videos first. HLS and DASH rows own their quality ceilings and show their queue feedback locally. Rows reuse their controls across metadata updates so quality and keyboard focus follow the source. Direct request diagnostics live under **More**. The native bridge reports whether an enqueue inserted a row using the existing request ID and quality deduplication.

The Mac queue groups jobs by activity, waiting state, errors, and history. Transfer controls remain per job. **More** exposes cancel and removal, and native Settings uses the existing SQLite preferences for the download destination and simultaneous download limit.

## Everyday queue controls

The Mac list combines title and output filename search with a section filter. Selection uses job IDs. Bulk actions operate on visible, eligible entries in a SQLite transaction. State conditions protect jobs that changed while the user was choosing an action. Active transfer shutdown and staging cleanup remain worker responsibilities.

The Add URL sheet checks response headers before offering quality and submits a stable request ID through the existing enqueue validator. It captures the destination per job and uses the existing collision-safe publisher. Optional macOS notifications observe transitions to Complete or Failed after the initial queue snapshot. Preferences for completion and failure alerts start disabled.

Verification used isolated queues. The manual URL fixture covers MP4, extensionless direct media, HLS and DASH responses, HTML and unsupported inputs, destination overrides, and duplicate submission. Recovery, concurrency and playable-output suites passed. Interactive selection and Notification Center delivery require a desktop walkthrough.

## Video coverage and stream output choices

The popup groups a discovered HLS rendition under its master only when an exact playlist URL establishes a unique parent. Player and finite-manifest duration are independent of resolution. Chrome and Add URL request available track languages from the packaged extractor on demand.

The version 1 queue message accepts optional audio language, subtitle language, and output container. A companion SQLite table stores nondefault choices. Defaults preserve existing job IDs. Alternate selections for the same source have separate job IDs and retain their settings on retry. The worker selects the audio language during extraction, embeds the requested subtitle, and uses the gated FFmpeg executable for container assembly. MKV is the default and the stream-copy fallback for MP4-incompatible tracks.

A regression fixture exposed overlapping timestamps when DASH periods reset their media timeline. The worker resolves relative media references against the original manifest, downloads each finite period separately and joins compatible tracks on the declared timeline. Validation checks individual and total durations. The fixture decodes both tracks and checks a distinct frame in the second period. The HLS fixture checks the selected language using a distinct tone and verifies the embedded subtitle text. See the coverage matrix in the README for tested inputs.

## Direct media redirects

Chrome can request a video through an entry URL that redirects to a time-varying delivery URL. For a direct media redirect confirmed by a successful browser response, keep one popup row and save the entry URL for the Mac to resolve when the download starts. Match player metadata against either URL so resolution and playback state can still update the row.

**Compare requests** reports hosts and HTTP statuses along the browser and Mac paths. After a 404, it tries a scoped referrer from Chrome when available. If Chrome sent a range without an available referrer, it checks a GET starting at byte zero and reports the returned content range. The diagnostic reads response headers and closes the connection.

An Ikisoda entry redirected successfully while its media server returned 404 to the native client. On the saved entry URL, a header probe with the observed referrer origin and `Range: bytes=0-` returned 206. A separate probe with the referrer origin alone returned 200. Direct jobs from Chrome now save observed referrers for each step, including the entry request. The worker applies each referrer only when the scheme, host, port and path match. If the same endpoint was observed with conflicting referrers, the worker omits that entry. Fresh downloads retain the ordinary GET, resume retains its existing range rules, and browser cookies, authorization values, and referrer query values stay out of the queue handoff.

When a probe ends at its entry URL, the comparison reports that the server issued no delivery URL. **Source Details** shows the Chrome evidence and the handoff URL. **Download Details** reads redacted request chains captured by the worker during direct transfer attempts. Each request has a timestamp and an optional byte range. The worker saves redirects and terminal statuses as they arrive, retains them with the queue record across relaunches, and deletes them with that record. Both views omit URL query values, cookies and authorization values from copied diagnostics. The Mac view shows the submitted URL for streams. Request tracing for manifests and individual tracks can be added separately.

## Dependable downloads

The worker retries transient HTTP and transport failures with bounded backoff under the existing process supervisor. Authorization, missing-source, selection, storage and verification failures give recovery guidance in the row. The app and worker honor the same optional data directory for isolated installation tests.

Finite HLS checkpointing starts with an exact media playlist using ordinary MPEG-TS segments and default selection. The effective playlist URL and full manifest bytes identify the rendition and segment order. Each completed segment has a local SHA-256 digest and a strong ETag when supplied. On recovery, a matching local digest and a conditional HTTP 304 with the matching strong ETag and effective segment URL authorize reuse. All other cases fetch new bytes. More complex playlists continue through yt-dlp. Direct transfers retain their independent If-Range validation.

The real Chrome for Testing handoff fixture passed first run, missing bridge, multiple sources, duplicate submission, browser closure during transfer, a temporary HLS outage, and offline audio/video decoding. Deterministic tests cover retry exhaustion, permanent HTTP errors, disk-full feedback, damaged local segments, changed playlists, weak validators, and changed remote segments. The popup checks both color schemes, accessible control names, keyboard traversal and focus during metadata changes. A native rendering check exercised the queue in Aqua and Dark Aqua. Native keyboard and accessibility-tree inspection verified search, Add URL, completed rows and recovery text. Spoken VoiceOver output still needs a listening pass.
