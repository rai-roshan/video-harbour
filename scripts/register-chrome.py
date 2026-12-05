#!/usr/bin/python3
import base64
import hashlib
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
bridge = root / "build/Video Harbor.app/Contents/Resources/engine.py"
if not bridge.is_file():
    raise SystemExit("Build the app first.")
manifest = json.loads((root / "extension/manifest.json").read_text())
digest = hashlib.sha256(base64.b64decode(manifest["key"])).hexdigest()[:32]
extension_id = "".join(chr(ord("a") + int(c, 16)) for c in digest)
folder = Path.home() / "Library/Application Support/Google/Chrome/NativeMessagingHosts"
folder.mkdir(parents=True, exist_ok=True)
host = {"name": "local.videoharbor.bridge", "description": "Video Harbor download queue",
        "path": str(bridge), "type": "stdio", "allowed_origins": ["chrome-extension://%s/" % extension_id]}
path = folder / (host["name"] + ".json")
path.write_text(json.dumps(host, indent=2))
print("Registered", path)
print("In chrome://extensions enable Developer mode and Load unpacked:", root / "extension")
