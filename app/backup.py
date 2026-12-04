"""Snapshots (zip files on the NAS) and off-site copies with rclone."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
import zipfile
from datetime import datetime


class Backups:
    def __init__(self, project_dir: str, backup_dir: str, remote: str | None,
                 keep: int = 30, at: str = "02:00"):
        self.project_dir = project_dir
        self.backup_dir = backup_dir
        self.remote = remote or None
        self.keep = keep
        self.at = at
        self.on_fail = None
        self.state = {"last": None, "ok": None, "message": "No backup run yet", "running": False}
        self._lock = threading.Lock()

    def snapshots(self):
        if not os.path.isdir(self.backup_dir):
            return []
        out = []
        for f in sorted(os.listdir(self.backup_dir), reverse=True):
            if f.endswith(".zip"):
                p = os.path.join(self.backup_dir, f)
                out.append({"file": f, "bytes": os.path.getsize(p),
                            "time": datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M")})
        return out

    def _zip(self) -> str:
        os.makedirs(self.backup_dir, exist_ok=True)
        name = os.path.basename(os.path.normpath(self.project_dir)).replace(" ", "_")
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        path = os.path.join(self.backup_dir, f"{name}_{stamp}.zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for base, _, files in os.walk(self.project_dir):
                for f in files:
                    if f.startswith(".tmp_"):
                        continue
                    full = os.path.join(base, f)
                    z.write(full, os.path.relpath(full, self.project_dir))
        snaps = sorted(f for f in os.listdir(self.backup_dir) if f.endswith(".zip"))
        for old in snaps[:-self.keep] if self.keep > 0 else []:
            os.remove(os.path.join(self.backup_dir, old))
        return path

    def _rclone(self) -> str:
        if not self.remote:
            return "off-site copy not configured"
        if shutil.which("rclone") is None:
            raise RuntimeError("rclone is not installed in the container")
        cmd = ["rclone", "sync", self.project_dir, self.remote,
               "--exclude", ".tmp_*", "--exclude", "nwProject.lock",
               "--exclude", "meta/scriptorium-push.json",
               "--backup-dir", self.remote.rstrip("/") + "_old/" + datetime.now().strftime("%Y-%m-%d_%H%M%S")]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout or "rclone failed").strip()[-500:])
        return f"copied to {self.remote}"

    def run(self) -> dict:
        if not self._lock.acquire(blocking=False):
            return self.state
        try:
            self.state["running"] = True
            msgs = []
            path = self._zip()
            msgs.append(f"snapshot {os.path.basename(path)}")
            msgs.append(self._rclone())
            self.state.update(ok=True, message="; ".join(msgs))
        except Exception as e:  # noqa: BLE001
            self.state.update(ok=False, message=str(e))
            if self.on_fail:
                try:
                    self.on_fail(str(e))
                except Exception:  # noqa: BLE001
                    pass
        finally:
            self.state["last"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            self.state["running"] = False
            self._lock.release()
        return self.state

    def start_scheduler(self):
        def loop():
            done_for = None
            while True:
                now = datetime.now()
                if now.strftime("%H:%M") == self.at and done_for != now.date():
                    done_for = now.date()
                    self.run()
                time.sleep(20)
        threading.Thread(target=loop, daemon=True).start()
