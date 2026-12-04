"""Native web push (the browser's own notifications, delivered by Apple/Google).

Keys and device subscriptions are stored in the project's meta folder in
scriptorium-push.json. novelWriter ignores that file, and the off-site backup
skips it.
"""
from __future__ import annotations

import base64
import json
import os
import threading
from datetime import datetime

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

DEFAULTS = {
    "reminder": True, "reminderTime": "19:00",
    "streakWarning": True, "streakTime": "21:30",
    "goalReached": True, "achievements": True, "levelUp": True,
    "sprintEnd": True, "backupFailed": True,
    "weekly": True, "weeklyDay": 6, "weeklyTime": "18:00",  # Sunday
}


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class Push:
    def __init__(self, meta_dir: str):
        self.path = os.path.join(meta_dir, "scriptorium-push.json")
        self.lock = threading.Lock()

    # ------------------------------------------------------------ storage
    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, self.path)

    def _keys(self) -> dict:
        with self.lock:
            data = self._load()
            if "privateKey" not in data or data["privateKey"].startswith("-----"):
                key = ec.generate_private_key(ec.SECP256R1())
                raw = key.private_numbers().private_value.to_bytes(32, "big")
                pub = key.public_key().public_bytes(serialization.Encoding.X962,
                                                    serialization.PublicFormat.UncompressedPoint)
                data.update(privateKey=_b64(raw), publicKey=_b64(pub))
                self._save(data)
            return data

    def public_key(self) -> str:
        return self._keys()["publicKey"]

    def settings(self) -> dict:
        return DEFAULTS | self._load().get("settings", {})

    def set_settings(self, s: dict):
        with self.lock:
            data = self._load()
            cur = DEFAULTS | data.get("settings", {})
            cur.update({k: v for k, v in s.items() if k in DEFAULTS})
            data["settings"] = cur
            self._save(data)
        return cur

    def devices(self) -> list:
        return [{"endpoint": s["subscription"]["endpoint"], "name": s.get("name", "Device"),
                 "added": s.get("added")} for s in self._load().get("subs", [])]

    def subscribe(self, sub: dict, name: str, origin: str):
        self._keys()
        with self.lock:
            data = self._load()
            subs = [s for s in data.get("subs", []) if s["subscription"]["endpoint"] != sub["endpoint"]]
            subs.append({"subscription": sub, "name": name or "Device",
                         "added": datetime.now().strftime("%Y-%m-%d %H:%M")})
            data["subs"] = subs
            if origin:
                data["origin"] = origin
            self._save(data)

    def unsubscribe(self, endpoint: str):
        with self.lock:
            data = self._load()
            data["subs"] = [s for s in data.get("subs", []) if s["subscription"]["endpoint"] != endpoint]
            self._save(data)

    # ------------------------------------------------------------ sending
    def send(self, title: str, body: str, kind: str | None = None, url: str = "/", tag: str | None = None) -> dict:
        """Send to every device. `kind` is a settings key; if it's switched off, nothing is sent."""
        if kind and not self.settings().get(kind, True):
            return {"sent": 0, "skipped": "turned off"}
        from pywebpush import WebPushException, webpush
        data = self._keys()
        subs = data.get("subs", [])
        if not subs:
            return {"sent": 0}
        payload = json.dumps({"title": title, "body": body, "url": url, "tag": tag or kind or "scriptorium"})
        sent, gone, errors = 0, [], []
        claims_sub = data.get("origin") or "mailto:scriptorium@example.com"
        for s in subs:
            try:
                webpush(s["subscription"], payload, vapid_private_key=data["privateKey"],
                        vapid_claims={"sub": claims_sub}, ttl=60 * 60 * 12, timeout=15)
                sent += 1
            except WebPushException as e:
                code = getattr(e.response, "status_code", None)
                if code in (404, 410):
                    gone.append(s["subscription"]["endpoint"])
                else:
                    errors.append(f"{s.get('name')}: {code or ''} {str(e)[:200]}")
            except Exception as e:  # noqa: BLE001
                errors.append(f"{s.get('name')}: {str(e)[:200]}")
        for ep in gone:
            self.unsubscribe(ep)
        return {"sent": sent, "removed": len(gone), "errors": errors}

    # ------------------------------------------------------------ once-a-day bookkeeping
    def once(self, key: str) -> bool:
        """True the first time it's called with this key; used so each reminder goes once a day."""
        with self.lock:
            data = self._load()
            done = data.setdefault("sentLog", {})
            if key in done:
                return False
            done[key] = datetime.now().isoformat(timespec="seconds")
            if len(done) > 400:  # keep the file small
                for k in sorted(done, key=done.get)[:-200]:
                    done.pop(k)
            self._save(data)
            return True
