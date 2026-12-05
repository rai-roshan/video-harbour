#!/bin/bash
set -eu
cd "$(dirname "$0")/.."
app="build/Video Harbor.app/Contents"
mkdir -p "$app/MacOS" "$app/Resources/bin" build/module-cache
for name in yt-dlp ffmpeg; do
    binary="build/tools/$name"
    if [[ ! -x "$binary" ]]; then binary="$(command -v "$name" || true)"; fi
    if [[ ! -x "$binary" ]]; then echo "Install $name or place its executable in build/tools/." >&2; exit 1; fi
    # Replace the inode so macOS does not reuse a cached signature for an old executable.
    staged="$(mktemp "$app/Resources/bin/.$name.XXXXXX")"
    cp -Lp "$binary" "$staged"
    mv -f "$staged" "$app/Resources/bin/$name"
done
swiftc -target "$(uname -m)-apple-macosx13.0" -parse-as-library -O -module-cache-path build/module-cache mac/*.swift -o "$app/MacOS/VideoHarbor"
cp extension/formats.json mac/engine.py mac/job_guard.py mac/stream_media.py mac/hls_resume.py mac/dash_periods.py mac/schema.sql "$app/Resources/"
mkdir -p "$app/Resources/gated"
install -m 755 mac/ffmpeg_gate.py "$app/Resources/gated/ffmpeg"
chmod +x "$app/Resources/engine.py"
cat > "$app/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.videoharbor.app</string>
<key>CFBundleName</key><string>Video Harbor</string>
<key>CFBundleExecutable</key><string>VideoHarbor</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSMinimumSystemVersion</key><string>13.0</string>
<key>CFBundleShortVersionString</key><string>0.1.0</string>
<key>CFBundleVersion</key><string>1</string>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
codesign --force --sign - "build/Video Harbor.app"
