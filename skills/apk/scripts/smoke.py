#!/usr/bin/env python3
"""Install an APK, verify a cold launch, and save a new PNG screenshot."""

import argparse
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time


class SmokeError(Exception):
    pass


def run(adb, serial, *args, timeout=30, check=True, binary=False):
    try:
        result = subprocess.run(
            [adb, "-s", serial, *args], capture_output=True, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SmokeError(str(exc)) from exc
    if check and result.returncode:
        detail = (result.stderr + result.stdout).decode("utf-8", "replace").strip()
        raise SmokeError(f"adb {args[0]} failed ({result.returncode}): {detail[-4000:]}")
    if binary:
        return result.stdout
    return result.returncode, result.stdout.decode("utf-8", "replace").strip()


def component_package(line):
    match = re.search(r"\b([A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*)/[\w.$]+", line)
    return match.group(1) if match else None


def foreground(adb, serial, package):
    _, activities = run(adb, serial, "shell", "dumpsys", "activity", "activities")
    # The full dump includes display focus on both older and newer Android builds.
    _, windows = run(adb, serial, "shell", "dumpsys", "window")
    resumed = [line.strip() for line in activities.splitlines()
               if re.search(r"\b(?:topResumedActivity|mResumedActivity)\s*[:=]", line)]
    focused = [line.strip() for line in windows.splitlines()
               if re.search(r"\bmCurrentFocus\s*=", line)]
    # A historical activity or mFocusedApp alone does not prove foreground focus.
    resumed_packages = [component_package(line) for line in resumed]
    focused_packages = [component_package(line) for line in focused]
    is_resumed = package in resumed_packages
    is_focused = package in focused_packages
    return is_resumed and is_focused, {"resumed": resumed, "focus": focused}


def process_ids(adb, serial, package):
    code, output = run(adb, serial, "shell", "pidof", package, check=False)
    if code == 0 and output and all(part.isdigit() for part in output.split()):
        return output.split()
    # Older Android builds may lack pidof. Match the NAME/CMD column, not substrings.
    for args in (("ps", "-A"), ("ps",)):
        code, output = run(adb, serial, "shell", *args, check=False)
        lines = output.splitlines()
        if code or not lines:
            continue
        header = lines[0].split()
        if "PID" not in header:
            continue
        pid_column = header.index("PID")
        pids = []
        for line in lines[1:]:
            fields = line.split()
            if len(fields) <= pid_column:
                continue
            if fields[-1] == package or fields[-1].startswith(package + ":"):
                if fields[pid_column].isdigit():
                    pids.append(fields[pid_column])
        if pids:
            return sorted(set(pids))
    return []


def verify_png(data):
    # Check the trusted adb stream's envelope; visual acceptance is a separate step.
    if (len(data) < 45 or not data.startswith(b"\x89PNG\r\n\x1a\n") or
            data[8:16] != b"\x00\x00\x00\rIHDR" or
            not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")):
        raise SmokeError("Screenshot is not a complete PNG")
    width, height = struct.unpack_from(">II", data, 16)
    if not width or not height:
        raise SmokeError("Screenshot PNG has invalid dimensions")
    return width, height


def apk_package(aapt, apk):
    try:
        result = subprocess.run([aapt, "dump", "badging", str(apk)],
                                capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SmokeError(f"Cannot inspect APK with aapt: {exc}") from exc
    output = result.stdout.decode("utf-8", "replace")
    match = re.search(r"^package:\s+name='([^']+)'", output, re.MULTILINE)
    if result.returncode or not match:
        raise SmokeError("aapt could not read the APK application ID")
    return match.group(1)


def save_new(path, data):
    # Link a complete, fsynced sibling file into place atomically, with no overwrite.
    descriptor, temporary = tempfile.mkstemp(prefix=".apk-smoke-", suffix=".png", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="Exact adb device serial")
    parser.add_argument("--apk", required=True, type=Path, help="APK file to install with -r")
    parser.add_argument("--package", required=True, help="Android application ID")
    parser.add_argument("--activity", required=True, help="Launch activity (.MainActivity or full class name)")
    parser.add_argument("--screenshot", required=True, type=Path, help="New PNG path; parent directory must exist")
    parser.add_argument("--adb", default="adb", help="adb executable (default: PATH)")
    parser.add_argument("--aapt", default=os.environ.get("AAPT", "aapt"),
                        help="aapt executable (default: AAPT environment variable or PATH)")
    args = parser.parse_args()
    identifier = r"[A-Za-z_][A-Za-z_0-9]*"
    if not re.fullmatch(identifier + r"(?:\." + identifier + r")+", args.package):
        parser.error("--package must be a dotted Android application ID")
    if not re.fullmatch(r"\.?[A-Za-z_$][A-Za-z_0-9$]*(?:\.[A-Za-z_$][A-Za-z_0-9$]*)*", args.activity):
        parser.error("--activity must be a class name, optionally starting with a dot")
    if not args.serial.strip():
        parser.error("--serial must not be empty")
    apk = args.apk.expanduser().resolve()
    screenshot = args.screenshot.expanduser().absolute()
    if not apk.is_file():
        parser.error("--apk must be an existing file")
    if not screenshot.parent.is_dir():
        parser.error("--screenshot parent directory must exist")
    if os.path.lexists(screenshot):
        parser.error("--screenshot already exists; choose a new path")
    try:
        actual_package = apk_package(args.aapt, apk)
        if actual_package != args.package:
            raise SmokeError(f"APK package mismatch: expected {args.package}, found {actual_package}")
        _, state = run(args.adb, args.serial, "get-state")
        if state != "device":
            raise SmokeError(f"Device is not ready: {state}")
        _, installed = run(args.adb, args.serial, "install", "-r", str(apk), timeout=180)
        if not re.search(r"^Success\s*$", installed, re.MULTILINE):
            raise SmokeError(f"APK installation was not confirmed: {installed[-4000:]}")
        component = args.package + "/" + args.activity
        _, launched = run(args.adb, args.serial, "shell", "am", "start", "-S", "-W", "-n", component, timeout=60)
        if not re.search(r"^Status:\s*ok\s*$", launched, re.MULTILINE) or re.search(r"^Error", launched, re.MULTILINE):
            raise SmokeError(f"Cold launch failed: {launched[-4000:]}")
        time.sleep(2)
        is_foreground, evidence = foreground(args.adb, args.serial, args.package)
        pids = process_ids(args.adb, args.serial, args.package)
        if not is_foreground or not pids:
            raise SmokeError("Post-launch check failed: " + json.dumps({
                "foreground": is_foreground, "pids": pids, **evidence
            }))
        png = run(args.adb, args.serial, "exec-out", "screencap", "-p", binary=True)
        width, height = verify_png(png)
        save_new(screenshot, png)
        print(json.dumps({"status": "passed", "package": args.package,
                          "foreground": True, "pids": pids, **evidence,
                          "screenshot": str(screenshot), "width": width, "height": height}))
        return 0
    except (SmokeError, OSError) as exc:
        print(f"smoke: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
