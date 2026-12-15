"""Regenerate backend/services/render_manifest_snapshot.json (the offline fallback of the render-edit manifest).

Usage:  python scripts/refresh_render_manifest.py /path/to/arch-render-plugin
Runs the plugin's own engine.scene_edit.manifest() (no network, no keys) and stores render_edit.compact() of it.
The live app always prefers GET /v1/edit/manifest from the deployed service; this file is only the fallback."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from backend.services import render_edit  # noqa: E402


def plugin_manifest(plugin: Path) -> dict:
    py = plugin / ".venv" / "bin" / "python"
    exe = str(py) if py.exists() else sys.executable
    out = subprocess.run([exe, "-c", "import json; from engine import scene_edit; print(json.dumps(scene_edit.manifest()))"],
                         cwd=str(plugin), capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def main():
    plugin = Path(sys.argv[1] if len(sys.argv) > 1 else "/workspace/arch-render-plugin")
    data = render_edit.compact(plugin_manifest(plugin))
    render_edit.SNAPSHOT.write_text(json.dumps(data, separators=(",", ":"), sort_keys=True))
    print("wrote", render_edit.SNAPSHOT, data["counts"])


if __name__ == "__main__":
    main()
