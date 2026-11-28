"""Local USB screen viewer. The caller owns the process for one service session."""
import re
import shutil
import subprocess
import os
from .connection import APPLE


class ScreenError(RuntimeError):
    pass


class ScreenController:
    def __init__(self, finder=shutil.which, spawn=subprocess.Popen):
        self.finder = finder
        self.spawn = spawn
        self.process = None

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    def start(self, brand, local_id, checker, *, mode="view", fullscreen=False,
              owner_confirmed=False):
        if owner_confirmed is not True:
            raise ScreenError("Consent required")
        if brand == APPLE or mode not in ("view", "control"):
            raise ScreenError("Unsupported screen mode")
        if not isinstance(local_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", local_id) or local_id.startswith(("-", "emulator-")):
            raise ScreenError("Invalid USB target")
        if self.running:
            raise ScreenError("Screen already open")
        binary = self.finder("scrcpy")
        adb = self.finder("adb")
        if not binary or not adb:
            raise ScreenError("Missing screen tools")
        status = checker(brand)
        if status.code != "ready" or status.local_id != local_id:
            raise ScreenError("Connection changed")
        args = [binary, "--serial=" + local_id, "--no-audio",
                "--no-clipboard-autosync", "--no-power-on",
                "--window-title=Mobile Service Hub - Android",
                "--max-size=1600", "--max-fps=30"]
        if mode == "view":
            args.append("--no-control")
        if fullscreen:
            args.append("--fullscreen")
        env = os.environ.copy()
        env["ADB"] = adb
        env.pop("ANDROID_SERIAL", None)
        env.pop("SCRCPY_SERVER_PATH", None)
        try:
            self.process = self.spawn(args, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        except OSError as exc:
            raise ScreenError("Could not open screen window") from exc

    def poll(self):
        if self.process is None:
            return None
        result = self.process.poll()
        if result is not None:
            self.process = None
        return result

    def stop(self):
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            except ProcessLookupError:
                process.wait(timeout=3)
        self.process = None
