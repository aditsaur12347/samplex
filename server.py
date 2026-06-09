#!/usr/bin/env python3
"""
SampleX — Qualcomm AI Sample Apps Automation Tool
Runs on the target device, accessible from host machine via browser.
Features:
  - SOC ID detection and display
  - Run individual or all AI applications
  - Real-time progress tracking with status bar
  - Real-time log parsing with severity filtering
  - Status/Results dashboard with pass/fail metrics
  - Enhanced dark-themed UI
"""

import http.server
import socketserver
import json
import subprocess
import os
import sys
import io
import importlib
import threading
import time
import signal
import socket
import urllib.parse
import urllib.request
from datetime import datetime
import re
import glob
import csv
import shutil
import concurrent.futures

# ─── Configuration ────────────────────────────────────────────────────────────
HOST = "0.0.0.0"
PORT = 8080
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(SCRIPT_DIR, "automation.log")
AUTOMATION_SCRIPTS_DIR = os.path.join(SCRIPT_DIR, "scripts")
STATUS_FILE = os.path.join(SCRIPT_DIR, "status.json")

os.makedirs(AUTOMATION_SCRIPTS_DIR, exist_ok=True)

# ─── QGenie AI Analysis Configuration ────────────────────────────────────────
QGENIE_API_URL = os.environ.get("QGENIE_API_URL", "")
QGENIE_API_KEY = os.environ.get("QGENIE_API_KEY", "")
QGENIE_MODEL = os.environ.get("QGENIE_MODEL", "")  # model name if required by endpoint

# ─── Global Progress State ────────────────────────────────────────────────────
PROGRESS = {
    "running": False,
    "current_app": "",
    "current_index": 0,
    "total_apps": 0,
    "phase": "idle",        # idle, running, completed, error
    "message": "",
    "started_at": "",
    "completed_at": "",
    "percent": 0,
    "results": [],          # list of {app, status, index}
    "output": "",           # final combined output
    "stderr": "",           # final combined stderr
    "returncode": 0,
}
PROGRESS_LOCK = threading.Lock()

# ─── Run Tracking & Stop Control ──────────────────────────────────────────────
# Records when the most recent test run started so the Log Parser can filter
# out log files that belong to earlier runs.
_LAST_RUN_START_TIME: float = 0.0
_RUN_TIME_LOCK = threading.Lock()
_STOP_REQUESTED: bool = False
_STOP_LOCK = threading.Lock()


def _request_stop() -> None:
    """Signal the running execution to stop, and immediately send CTRL+C
    (SIGINT) to the currently running GStreamer process via the framework
    config module so the process is killed right away."""
    global _STOP_REQUESTED
    with _STOP_LOCK:
        _STOP_REQUESTED = True
    # Delegate to framework.config which tracks and kills the live process.
    try:
        import framework.config as fc
        fc.request_stop()
    except Exception:
        pass


def _clear_stop() -> None:
    """Clear the stop flag (called at the start of a new run)."""
    global _STOP_REQUESTED
    with _STOP_LOCK:
        _STOP_REQUESTED = False
    # Also clear the framework-level stop flag so a new run can proceed.
    try:
        import framework.config as fc
        fc.clear_stop()
    except Exception:
        pass


def _is_stop_requested() -> bool:
    """Check if a stop has been requested."""
    with _STOP_LOCK:
        return _STOP_REQUESTED


def _set_run_start_time() -> None:
    """Record the wall-clock time at which the current test run begins.
    Also clears the in-memory log cache so the Log Parser starts fresh."""
    global _LAST_RUN_START_TIME
    with _RUN_TIME_LOCK:
        _LAST_RUN_START_TIME = time.time()
    _clear_log_cache()


def _get_run_start_time() -> float:
    """Return the start time of the most recent test run (0 if none yet)."""
    with _RUN_TIME_LOCK:
        return _LAST_RUN_START_TIME


# ─── In-Memory Log Cache (Log Parser) ─────────────────────────────────────────
# Stores ERROR/CRITICAL/WARNING log entries captured at execution time.
# Keyed by app_name -> test_case_name -> list of log entry dicts.
# Max 200 entries per test case (keeps the LATEST lines only).
_LOG_CACHE: dict = {}  # {app_name: {test_case_name: [{"level":..., "message":..., "line":...}, ...]}}
_LOG_CACHE_LOCK = threading.Lock()
_MAX_LINES_PER_TC = 5000

# Regex for severity levels we care about (case-sensitive).
_LOG_SEVERITY_RE = re.compile(
    r'^\d+:\d+:\d+\.\d+\s+\d+\s+0x[0-9a-fA-F]+\s+'
    r'(ERROR|CRITICAL|FATAL|WARNING|WARN|INFO)\s+'
    r'(\S+)\s+\S+\s+(.*)',
)


def _clear_log_cache() -> None:
    """Clear all cached log entries (called at the start of a new run)."""
    with _LOG_CACHE_LOCK:
        _LOG_CACHE.clear()


def _capture_logs_for_test_case(app_name: str, test_case_name: str, gst_log_path: str = "") -> None:
    """Read the LAST _MAX_LINES_PER_TC ERROR/WARNING/CRITICAL lines from the
    GStreamer debug log file for a completed test case and store them in the cache.

    This is called right after each test case finishes (from the write_status_file hook).
    It reads the file ONCE at completion time so the API can serve cached results instantly.

    If gst_log_path is not provided, it is guessed from the app/test-case naming convention.
    """
    # Determine log file path if not provided
    if not gst_log_path:
        app_dir = os.path.join(SCRIPT_DIR, app_name)
        # Convention: <app_dir>/<use_case_name>_gst.log
        gst_log_path = os.path.join(app_dir, f"{test_case_name}_gst.log")

    if not os.path.isfile(gst_log_path):
        # Try alternate: some test cases use a slightly different naming
        # e.g., the file might be in the directory with the app name
        app_dir = os.path.join(SCRIPT_DIR, app_name)
        if os.path.isdir(app_dir):
            # Search for a matching _gst.log file
            for fname in os.listdir(app_dir):
                if fname.endswith("_gst.log") and test_case_name in fname:
                    gst_log_path = os.path.join(app_dir, fname)
                    break
            else:
                # No matching file found — nothing to cache
                return
        else:
            return

    # Read the file from the END to collect the latest error/warning lines.
    # On embedded devices these files can be very large (multi-MB), so we read
    # only the tail portion (last 2 MB max) to keep I/O bounded.
    entries: list = []
    _TAIL_BYTES = 2 * 1024 * 1024  # 2 MB tail read limit

    try:
        file_size = os.path.getsize(gst_log_path)
        with open(gst_log_path, "r", encoding="utf-8", errors="replace") as f:
            # Seek to tail if file is large
            if file_size > _TAIL_BYTES:
                f.seek(file_size - _TAIL_BYTES)
                f.readline()  # discard partial first line

            for line_num, line in enumerate(f, 1):
                line_s = line.rstrip("\n\r")
                if not line_s:
                    continue
                m = _LOG_SEVERITY_RE.match(line_s)
                if m:
                    level = m.group(1)
                    # Keep ERROR, CRITICAL, WARNING, INFO (case-sensitive)
                    if level == "ERROR" or level == "CRITICAL":
                        pass  # keep as-is
                    elif level == "WARNING":
                        pass  # keep as-is
                    elif level == "WARN":
                        level = "WARN"
                    elif level == "FATAL":
                        level = "CRITICAL"
                    elif level == "INFO":
                        pass  # keep as-is
                    else:
                        continue  # skip DEBUG, LOG, TRACE, etc.
                    category = m.group(2)
                    msg = m.group(3)
                    entries.append({
                        "level": level,
                        "message": f"[{category}] {msg}",
                        "category": category,
                        "line": line_num,
                    })
                else:
                    # Plain-text lines — case-sensitive match only
                    if "ERROR" in line_s or "CRITICAL" in line_s:
                        entries.append({
                            "level": "ERROR",
                            "message": line_s,
                            "category": "",
                            "line": line_num,
                        })
                    elif "WARN" in line_s:
                        entries.append({
                            "level": "WARN",
                            "message": line_s,
                            "category": "",
                            "line": line_num,
                        })
                    elif "INFO" in line_s:
                        entries.append({
                            "level": "INFO",
                            "message": line_s,
                            "category": "",
                            "line": line_num,
                        })
    except Exception:
        return

    # Keep only the LATEST _MAX_LINES_PER_TC entries (tail)
    tail_entries = entries[-_MAX_LINES_PER_TC:]

    # Store in cache
    with _LOG_CACHE_LOCK:
        if app_name not in _LOG_CACHE:
            _LOG_CACHE[app_name] = {}
        _LOG_CACHE[app_name][test_case_name] = tail_entries


# ─── Device Info Cache ────────────────────────────────────────────────────────
# Cache device/SOC info for 60 seconds to avoid spawning subprocesses on every
# /api/info poll (the UI polls every 60 s; without caching each poll runs
# `uname -r` and `df -h`, exhausting PIDs/FDs on resource-constrained devices).
_INFO_CACHE_TTL = 60  # seconds
_INFO_CACHE_LOCK = threading.Lock()
_SOC_INFO_CACHE: dict = {"data": None, "ts": 0.0}
_DEVICE_INFO_CACHE: dict = {"data": None, "ts": 0.0}


def reset_progress():
    """Reset progress state for a new run."""
    with PROGRESS_LOCK:
        PROGRESS["running"] = False
        PROGRESS["current_app"] = ""
        PROGRESS["current_index"] = 0
        PROGRESS["total_apps"] = 0
        PROGRESS["phase"] = "idle"
        PROGRESS["message"] = ""
        PROGRESS["started_at"] = ""
        PROGRESS["completed_at"] = ""
        PROGRESS["percent"] = 0
        PROGRESS["results"] = []
        PROGRESS["output"] = ""
        PROGRESS["stderr"] = ""
        PROGRESS["returncode"] = 0


def update_progress(**kwargs):
    """Thread-safe update of progress state."""
    with PROGRESS_LOCK:
        for k, v in kwargs.items():
            if k in PROGRESS:
                PROGRESS[k] = v


def get_progress():
    """Thread-safe read of progress state."""
    with PROGRESS_LOCK:
        data = dict(PROGRESS)
        # Include test case sub-progress
        data["tc_index"] = PROGRESS.get("_tc_index", 0)
        data["tc_total"] = PROGRESS.get("_tc_total", 0)
        data["tc_results"] = list(PROGRESS.get("_tc_results", []))
        data["total_test_cases"] = PROGRESS.get("total_test_cases", 0)
        data["completed_test_cases"] = PROGRESS.get("completed_test_cases", 0)
        return data


def get_soc_info():
    """Detect Qualcomm SoC information from the target device (cached for 60 s)."""
    with _INFO_CACHE_LOCK:
        if _SOC_INFO_CACHE["data"] is not None and (time.monotonic() - _SOC_INFO_CACHE["ts"]) < _INFO_CACHE_TTL:
            return dict(_SOC_INFO_CACHE["data"])

    soc_info = {
        "soc_id": "N/A",
        "soc_name": "N/A",
        "machine": "N/A",
        "family": "N/A",
        "revision": "N/A",
        "serial": "N/A",
    }
    soc_paths = {
        "soc_id": "/sys/devices/soc0/soc_id",
        "machine": "/sys/devices/soc0/machine",
        "family": "/sys/devices/soc0/family",
        "revision": "/sys/devices/soc0/revision",
        "serial": "/sys/devices/soc0/serial_number",
    }
    for key, path in soc_paths.items():
        try:
            with open(path, "r") as f:
                soc_info[key] = f.read().strip()
        except Exception:
            pass

    if soc_info["soc_id"] == "N/A":
        try:
            with open("/sys/devices/platform/soc/soc_id", "r") as f:
                soc_info["soc_id"] = f.read().strip()
        except Exception:
            pass

    if soc_info["soc_id"] == "N/A":
        try:
            with open("/proc/cpuinfo", "r") as f:
                cpuinfo = f.read()
            for line in cpuinfo.splitlines():
                if "Hardware" in line:
                    hw = line.split(":", 1)[-1].strip()
                    soc_info["machine"] = hw
                    match = re.search(r'(QC[SM]\d+|SA\d+|SDM\d+|SM\d+|QRB\d+)', hw, re.IGNORECASE)
                    if match:
                        soc_info["soc_id"] = match.group(1)
        except Exception:
            pass

    try:
        result = subprocess.run(["uname", "-r"], capture_output=True, text=True, timeout=5)
        kernel_ver = result.stdout.strip()
        for pattern in [r'(qcm\d+)', r'(qcs\d+)', r'(sa\d+)', r'(rb\d+)', r'(\d{4})']:
            match = re.search(pattern, kernel_ver, re.IGNORECASE)
            if match:
                if soc_info["soc_id"] == "N/A":
                    soc_info["soc_id"] = match.group(1).upper()
                break
    except Exception:
        pass

    soc_id_to_name = {
        "356": "QCS8300", "377": "QCS8275", "568": "QCS9075",
        "603": "QCS615", "640": "QCS610", "475": "QCS6490",
        "519": "QCS5430", "530": "SA8155P", "415": "QCS8550",
        "557": "QCS6490", "536": "SA8295P", "615": "SA8775P",
        "525": "QRB5165", "457": "QCS8250", "443": "SM8350",
        "501": "SM8450", "591": "SM8550", "614": "SM8650",
        "588": "QCS9100", "589": "QCS8550", "590": "SA8650P",
        "487": "QRB4210", "467": "QRB2210", "518": "QCS5430",
        "365": "QCS405", "341": "QCS605", "378": "QCS615",
        "468": "QCM6490", "545": "QCM8550",
    }
    if soc_info["soc_id"] in soc_id_to_name:
        soc_info["soc_name"] = soc_id_to_name[soc_info["soc_id"]]

    # If soc_name still N/A, try to derive from machine field
    if soc_info["soc_name"] == "N/A" and soc_info["machine"] != "N/A":
        # Machine field often contains the chip name directly (e.g. "Qualcomm Technologies, Inc. QCS8300")
        machine_upper = soc_info["machine"].upper()
        match = re.search(r'(QC[SM]\d+|SA\d+[A-Z]*|SDM\d+|SM\d+|QRB\d+|IPQ\d+)', machine_upper)
        if match:
            soc_info["soc_name"] = match.group(1)

    # Also try /proc/device-tree/model (common on ARM Linux)
    if soc_info["soc_name"] == "N/A":
        try:
            with open("/proc/device-tree/model", "r") as f:
                model = f.read().strip().rstrip('\x00')
            if model:
                if soc_info["machine"] == "N/A":
                    soc_info["machine"] = model
                match = re.search(r'(QC[SM]\d+|SA\d+[A-Z]*|SDM\d+|SM\d+|QRB\d+|IPQ\d+)', model.upper())
                if match:
                    soc_info["soc_name"] = match.group(1)
        except Exception:
            pass

    # Try /sys/firmware/devicetree/base/model as fallback
    if soc_info["soc_name"] == "N/A":
        try:
            with open("/sys/firmware/devicetree/base/model", "r") as f:
                model = f.read().strip().rstrip('\x00')
            if model:
                if soc_info["machine"] == "N/A":
                    soc_info["machine"] = model
                match = re.search(r'(QC[SM]\d+|SA\d+[A-Z]*|SDM\d+|SM\d+|QRB\d+|IPQ\d+)', model.upper())
                if match:
                    soc_info["soc_name"] = match.group(1)
        except Exception:
            pass

    # If we have a soc_id that looks like a chip name (e.g., "QCS8300"), use it as soc_name
    if soc_info["soc_name"] == "N/A" and soc_info["soc_id"] != "N/A":
        if re.match(r'^(QC[SM]|SA|SDM|SM|QRB|IPQ)', soc_info["soc_id"], re.IGNORECASE):
            soc_info["soc_name"] = soc_info["soc_id"].upper()

    with _INFO_CACHE_LOCK:
        _SOC_INFO_CACHE["data"] = dict(soc_info)
        _SOC_INFO_CACHE["ts"] = time.monotonic()

    return soc_info


def get_device_info():
    """Collect basic device/system information (cached for 60 s)."""
    with _INFO_CACHE_LOCK:
        if _DEVICE_INFO_CACHE["data"] is not None and (time.monotonic() - _DEVICE_INFO_CACHE["ts"]) < _INFO_CACHE_TTL:
            # Always refresh the timestamp field so the UI shows current time
            cached = dict(_DEVICE_INFO_CACHE["data"])
            cached["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return cached

    info = {}
    try:
        info["hostname"] = socket.gethostname()
    except Exception:
        info["hostname"] = "unknown"
    try:
        info["ip_address"] = socket.gethostbyname(socket.gethostname())
    except Exception:
        info["ip_address"] = "unknown"
    try:
        with open("/proc/version", "r") as f:
            info["kernel"] = f.read().strip()
    except Exception:
        info["kernel"] = "N/A"
    try:
        with open("/proc/cpuinfo", "r") as f:
            cpuinfo = f.read()
        for line in cpuinfo.splitlines():
            if "Hardware" in line or "model name" in line:
                info["cpu"] = line.split(":", 1)[-1].strip()
                break
        else:
            info["cpu"] = "N/A"
    except Exception:
        info["cpu"] = "N/A"
    try:
        with open("/proc/meminfo", "r") as f:
            meminfo = f.read()
        for line in meminfo.splitlines():
            if line.startswith("MemTotal"):
                kb = int(line.split()[1])
                info["memory_total"] = f"{kb // 1024} MB"
            if line.startswith("MemAvailable"):
                kb = int(line.split()[1])
                info["memory_available"] = f"{kb // 1024} MB"
    except Exception:
        info["memory_total"] = "N/A"
        info["memory_available"] = "N/A"
    try:
        result = subprocess.run(["df", "-h", "/"], capture_output=True, text=True, timeout=5)
        lines = result.stdout.strip().splitlines()
        if len(lines) >= 2:
            parts = lines[1].split()
            info["disk_total"] = parts[1] if len(parts) > 1 else "N/A"
            info["disk_available"] = parts[3] if len(parts) > 3 else "N/A"
    except Exception:
        info["disk_total"] = "N/A"
        info["disk_available"] = "N/A"

    soc = get_soc_info()
    info["soc_id"] = soc["soc_id"]
    info["soc_name"] = soc["soc_name"]
    info["soc_machine"] = soc["machine"]
    info["soc_family"] = soc["family"]
    info["soc_revision"] = soc["revision"]
    info["soc_serial"] = soc["serial"]
    info["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with _INFO_CACHE_LOCK:
        _DEVICE_INFO_CACHE["data"] = dict(info)
        _DEVICE_INFO_CACHE["ts"] = time.monotonic()

    return info


def get_app_names():
    """Scan framework files and extract APP_NAME values."""
    FALLBACK_APPS = [
        "gst-ai-audio-classification", "gst-ai-classification",
        "gst-ai-daisychain-detection-classification", "gst-ai-daisychain-detection-pose",
        "gst-ai-event-encoder", "gst-ai-face-detection", "gst-ai-face-recognition",
        "gst-ai-meta-data-parser", "gst-ai-monodepth",
        "gst-ai-multi-input-output-object-detection", "gst-ai-multistream-batch-inference",
        "gst-ai-multistream-inference", "gst-ai-object-detection",
        "gst-ai-parallel-inference", "gst-ai-pose-detection",
        "gst-ai-segmentation", "gst-ai-superresolution",
    ]
    apps = []
    framework_dir = os.path.join(SCRIPT_DIR, "framework")
    try:
        for fname in sorted(os.listdir(framework_dir)):
            if fname.startswith("gst_ai") and fname.endswith(".py"):
                fpath = os.path.join(framework_dir, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        content = f.read()
                    match = re.search(r'APP_NAME\s*=\s*\[\s*["\']([^"\']+)["\']\s*\]', content)
                    if match:
                        apps.append(match.group(1))
                except Exception:
                    continue
    except Exception:
        pass
    return sorted(apps) if apps else FALLBACK_APPS


def run_command(command, timeout=60):
    """Execute a shell command and return output."""
    log_entry = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] CMD: {command}\n"
    try:
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True,
            timeout=timeout, cwd=SCRIPT_DIR,
        )
        output = result.stdout
        error = result.stderr
        returncode = result.returncode
        log_entry += f"  STDOUT: {output[:500]}\n  STDERR: {error[:200]}\n  RC: {returncode}\n"
    except subprocess.TimeoutExpired:
        output = ""
        error = f"Command timed out after {timeout} seconds"
        returncode = -1
        log_entry += f"  TIMEOUT after {timeout}s\n"
    except Exception as e:
        output = ""
        error = str(e)
        returncode = -1
        log_entry += f"  ERROR: {e}\n"
    try:
        with open(LOG_FILE, "a") as lf:
            lf.write(log_entry)
    except Exception:
        pass
    return {"stdout": output, "stderr": error, "returncode": returncode}


def check_internet_connectivity(timeout=5):
    """Return True if the target device has working internet connectivity.

    Tries a couple of reliable hosts so a single endpoint being blocked does
    not produce a false negative. Uses a raw TCP socket connect (port 443)
    which works even when ICMP/ping is disabled on the device.
    """
    hosts = [
        ("8.8.8.8", 53),                # Google public DNS
        ("1.1.1.1", 53),                # Cloudflare DNS
        ("raw.githubusercontent.com", 443),  # where artifacts are fetched from
        ("github.com", 443),
    ]
    for host, port in hosts:
        try:
            s = socket.create_connection((host, port), timeout=timeout)
            s.close()
            return True
        except Exception:
            continue
    return False


# ─── Artifact Download State ──────────────────────────────────────────────────
ARTIFACT_STATE = {
    "running": False,
    "phase": "idle",      # idle, running, completed, error
    "message": "",
    "output": "",
    "returncode": None,
    "started_at": "",
    "completed_at": "",
}
ARTIFACT_LOCK = threading.Lock()


def _update_artifact_state(**kwargs):
    with ARTIFACT_LOCK:
        for k, v in kwargs.items():
            if k in ARTIFACT_STATE:
                ARTIFACT_STATE[k] = v


def get_artifact_state():
    with ARTIFACT_LOCK:
        return dict(ARTIFACT_STATE)


def run_artifact_download_background():
    """Run scripts/download_artifacts.sh in the background, streaming progress
    into ARTIFACT_STATE so the UI can poll /api/artifact_progress."""
    script_path = os.path.join(AUTOMATION_SCRIPTS_DIR, "download_artifacts.sh")
    _update_artifact_state(
        running=True, phase="running",
        message="Downloading models, labels and media files...",
        output="", returncode=None,
        started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        completed_at="",
    )
    if not os.path.isfile(script_path):
        _update_artifact_state(
            running=False, phase="error",
            message="download_artifacts.sh not found in scripts/.",
            returncode=-1,
            completed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        return
    try:
        os.chmod(script_path, 0o755)
    except Exception:
        pass
    try:
        proc = subprocess.Popen(
            ["bash", script_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, cwd=SCRIPT_DIR,
        )
        collected = []
        for line in iter(proc.stdout.readline, ""):
            if not line:
                break
            collected.append(line.rstrip("\n"))
            # Keep only the last 400 lines in memory
            if len(collected) > 400:
                collected = collected[-400:]
            _update_artifact_state(output="\n".join(collected))
        proc.stdout.close()
        rc = proc.wait()
        phase = "completed" if rc == 0 else "error"
        msg = ("Artifacts downloaded successfully." if rc == 0
               else f"Download script exited with code {rc}.")
        _update_artifact_state(
            running=False, phase=phase, message=msg, returncode=rc,
            output="\n".join(collected),
            completed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
    except Exception as e:
        _update_artifact_state(
            running=False, phase="error",
            message=f"Failed to run download script: {e}",
            returncode=-1,
            completed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )


def run_app_module(app_name, delete_status=True):
    """Directly import and call the framework module's run() function."""
    module_name = app_name.replace("-", "_")
    module_path = os.path.join(SCRIPT_DIR, "framework", f"{module_name}.py")
    if not os.path.isfile(module_path):
        return {"stdout": "", "stderr": f"Module file not found: framework/{module_name}.py", "returncode": -1}

    automation_dir = SCRIPT_DIR
    original_cwd = os.getcwd()
    captured = io.StringIO()
    original_stdout = sys.stdout
    try:
        os.chdir(automation_dir)
        if delete_status:
            status_json = os.path.join(automation_dir, "status.json")
            if os.path.isfile(status_json):
                os.remove(status_json)
        if automation_dir not in sys.path:
            sys.path.insert(0, automation_dir)
        sys.stdout = captured
        module = importlib.import_module(f"framework.{module_name}")
        importlib.reload(module)
        module.run()
        output = captured.getvalue()
        return {"stdout": output if output else f"{app_name}.run() completed successfully.", "stderr": "", "returncode": 0}
    except Exception as e:
        output = captured.getvalue()
        return {"stdout": output, "stderr": str(e), "returncode": -1}
    finally:
        sys.stdout = original_stdout
        os.chdir(original_cwd)


def count_module_test_cases(app_name):
    """Count the number of test configs in a framework module without running it."""
    module_name = app_name.replace("-", "_")
    try:
        module = importlib.import_module(f"framework.{module_name}")
        importlib.reload(module)
        # Look for *_configs lists in the module
        for attr_name in dir(module):
            if attr_name.endswith("_configs") or attr_name.endswith("_config"):
                val = getattr(module, attr_name)
                if isinstance(val, list) and len(val) > 0:
                    return len(val)
        # Fallback: check for common patterns
        for attr_name in dir(module):
            val = getattr(module, attr_name, None)
            if isinstance(val, list) and len(val) > 0 and isinstance(val[0], dict):
                return len(val)
    except Exception:
        pass
    return 0


def _install_progress_hook():
    """Monkey-patch framework.config.write_status_file to update progress on each test case."""
    try:
        import framework.config as fc
        original_write_status = fc.write_status_file

        def hooked_write_status_file(use_case_name, status):
            # Call original
            original_write_status(use_case_name, status)
            # Capture error snippet if test case failed
            error_snippet = ""
            try:
                error_snippet = fc._last_error_snippet or ""
            except AttributeError:
                pass
            # Update progress with test case info
            with PROGRESS_LOCK:
                tc_idx = PROGRESS.get("_tc_index", 0) + 1
                tc_total = PROGRESS.get("_tc_total", 0)
                app = PROGRESS.get("current_app", "")
                PROGRESS["_tc_index"] = tc_idx
                if tc_total > 0:
                    PROGRESS["message"] = f"Running app {PROGRESS.get('current_index',0)}/{PROGRESS.get('total_apps',0)}: {app} — test case {tc_idx}/{tc_total} ({use_case_name})"
                else:
                    PROGRESS["message"] = f"Running app {PROGRESS.get('current_index',0)}/{PROGRESS.get('total_apps',0)}: {app} — test case {tc_idx} ({use_case_name})"
                # Add to sub-results with error info
                sub_results = PROGRESS.get("_tc_results", [])
                tc_entry = {"name": use_case_name, "status": status, "index": tc_idx}
                if status != "WORKING" and error_snippet:
                    tc_entry["error"] = error_snippet
                sub_results.append(tc_entry)
                PROGRESS["_tc_results"] = sub_results

            # ── Capture GStreamer logs into in-memory cache ──────────────
            # This runs right after the test case finishes, reading the
            # *_gst.log file ONCE and caching the last 200 error/warning lines.
            try:
                with PROGRESS_LOCK:
                    current_app = PROGRESS.get("current_app", "")
                if current_app:
                    _capture_logs_for_test_case(current_app, use_case_name)
            except Exception:
                pass  # Never let log capture break the test flow

        fc.write_status_file = hooked_write_status_file
        return original_write_status
    except Exception:
        return None


def _uninstall_progress_hook(original_fn):
    """Restore original write_status_file."""
    if original_fn:
        try:
            import framework.config as fc
            fc.write_status_file = original_fn
        except Exception:
            pass


def run_all_app_modules_background():
    """Run all 17 AI application modules sequentially with progress updates (background thread)."""
    # Record run start time BEFORE any log files are written so the Log Parser
    # can filter out *_gst.log files that belong to earlier runs.
    _set_run_start_time()
    _clear_stop()

    ALL_APPS = [
        "gst-ai-audio-classification", "gst-ai-classification",
        "gst-ai-daisychain-detection-classification", "gst-ai-daisychain-detection-pose",
        "gst-ai-event-encoder", "gst-ai-face-detection", "gst-ai-face-recognition",
        "gst-ai-meta-data-parser", "gst-ai-monodepth",
        "gst-ai-multi-input-output-object-detection", "gst-ai-multistream-batch-inference",
        "gst-ai-multistream-inference", "gst-ai-object-detection",
        "gst-ai-parallel-inference", "gst-ai-pose-detection",
        "gst-ai-segmentation", "gst-ai-superresolution",
    ]
    total = len(ALL_APPS)
    combined_stdout = []
    combined_stderr = []
    overall_returncode = 0

    status_json_path = os.path.join(SCRIPT_DIR, "status.json")
    if os.path.isfile(status_json_path):
        os.remove(status_json_path)

    # Count total test cases across all apps
    app_tc_counts = {}
    total_test_cases = 0
    for app_name in ALL_APPS:
        count = count_module_test_cases(app_name)
        app_tc_counts[app_name] = count
        total_test_cases += count

    update_progress(
        running=True,
        phase="running",
        total_apps=total,
        current_index=0,
        current_app="Initializing...",
        message=f"Starting execution of {total} applications ({total_test_cases} total test cases)",
        percent=0,
        results=[],
        started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )
    with PROGRESS_LOCK:
        PROGRESS["_tc_index"] = 0
        PROGRESS["_tc_total"] = 0
        PROGRESS["_tc_results"] = []
        PROGRESS["total_test_cases"] = total_test_cases
        PROGRESS["completed_test_cases"] = 0

    # Install hook to track individual test cases
    original_write_status = _install_progress_hook()

    combined_stdout.append(f"{'='*60}")
    combined_stdout.append(f"test-all-ai-application: Running all {total} AI applications ({total_test_cases} test cases)")
    combined_stdout.append(f"{'='*60}\n")

    completed_tc_so_far = 0
    for idx, app_name in enumerate(ALL_APPS, 1):
        tc_count = app_tc_counts.get(app_name, 0)
        percent = int((completed_tc_so_far / max(total_test_cases, 1)) * 100)

        with PROGRESS_LOCK:
            PROGRESS["_tc_index"] = 0
            PROGRESS["_tc_total"] = tc_count
            PROGRESS["_tc_results"] = []

        update_progress(
            current_index=idx,
            current_app=app_name,
            message=f"Running app {idx}/{total}: {app_name} (0/{tc_count} test cases)",
            percent=percent,
        )

        combined_stdout.append(f"\n[{idx}/{total}] {'='*50}")
        combined_stdout.append(f"[{idx}/{total}] Running: {app_name} ({tc_count} test cases)")
        combined_stdout.append(f"[{idx}/{total}] {'='*50}")

        # Check stop flag before running next app
        if _is_stop_requested():
            combined_stdout.append(f"\n[{idx}/{total}] *** STOPPED BY USER ***")
            update_progress(message=f"Stopped by user after {idx-1}/{total} apps")
            break

        result = run_app_module(app_name, delete_status=False)

        if result["stdout"]:
            combined_stdout.append(result["stdout"])
        if result["stderr"]:
            combined_stderr.append(f"[{app_name}] {result['stderr']}")

        app_status = "PASS" if result["returncode"] == 0 else "FAIL"
        if result["returncode"] != 0:
            overall_returncode = result["returncode"]
            combined_stdout.append(f"[{idx}/{total}] {app_name}: FAILED (exit code: {result['returncode']})")
        else:
            combined_stdout.append(f"[{idx}/{total}] {app_name}: COMPLETED")

        completed_tc_so_far += tc_count if tc_count > 0 else 1

        # Update results list
        with PROGRESS_LOCK:
            PROGRESS["results"].append({
                "index": idx,
                "app": app_name,
                "status": app_status,
                "returncode": result["returncode"],
                "test_cases": tc_count,
            })
            PROGRESS["completed_test_cases"] = completed_tc_so_far

    combined_stdout.append(f"\n{'='*60}")
    combined_stdout.append(f"All {total} AI applications completed ({total_test_cases} test cases).")
    combined_stdout.append(f"{'='*60}")

    final_output = "\n".join(combined_stdout)
    final_stderr = "\n".join(combined_stderr)

    # Uninstall hook
    _uninstall_progress_hook(original_write_status)

    update_progress(
        running=False,
        phase="completed",
        current_app="All Done",
        message=f"Completed all {total} applications ({total_test_cases} test cases)",
        percent=100,
        completed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        output=final_output,
        stderr=final_stderr,
        returncode=overall_returncode,
    )

    # Save results to history
    save_results_to_history()


def run_single_app_background(app_name):
    """Run a single app module in background with progress updates."""
    # Record run start time BEFORE any log files are written.
    _set_run_start_time()
    # Clear any stale stop flag from a previous run so this run can proceed.
    _clear_stop()

    tc_count = count_module_test_cases(app_name)

    update_progress(
        running=True,
        phase="running",
        total_apps=1,
        current_index=1,
        current_app=app_name,
        message=f"Running {app_name} (0/{tc_count} test cases)",
        percent=0,
        results=[],
        started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )
    with PROGRESS_LOCK:
        PROGRESS["_tc_index"] = 0
        PROGRESS["_tc_total"] = tc_count
        PROGRESS["_tc_results"] = []
        PROGRESS["total_test_cases"] = tc_count
        PROGRESS["completed_test_cases"] = 0

    # Install hook
    original_write_status = _install_progress_hook()

    result = run_app_module(app_name, delete_status=True)

    # Uninstall hook
    _uninstall_progress_hook(original_write_status)

    app_status = "PASS" if result["returncode"] == 0 else "FAIL"

    with PROGRESS_LOCK:
        PROGRESS["results"].append({
            "index": 1,
            "app": app_name,
            "status": app_status,
            "returncode": result["returncode"],
            "test_cases": tc_count,
        })
        PROGRESS["completed_test_cases"] = tc_count

    update_progress(
        running=False,
        phase="completed",
        current_app=app_name,
        message=f"Completed: {app_name} ({tc_count} test cases)",
        percent=100,
        completed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        output=result["stdout"],
        stderr=result["stderr"],
        returncode=result["returncode"],
    )

    # Save results to history
    save_results_to_history()


def list_scripts():
    """List available automation scripts."""
    scripts = []
    try:
        for fname in sorted(os.listdir(AUTOMATION_SCRIPTS_DIR)):
            fpath = os.path.join(AUTOMATION_SCRIPTS_DIR, fname)
            if os.path.isfile(fpath):
                scripts.append({"name": fname, "path": fpath})
    except Exception:
        pass
    return scripts


def read_log(lines=1000):
    """Read last N lines from the log file."""
    try:
        with open(LOG_FILE, "r") as lf:
            all_lines = lf.readlines()
        return "".join(all_lines[-lines:])
    except FileNotFoundError:
        return "No log entries yet."
    except Exception as e:
        return f"Error reading log: {e}"


# GStreamer structured log line pattern (case-sensitive level field):
# "0:00:01.234567890  1234 0x7f1234567890 ERROR   GST_CATEGORY file.c:123:func: message"
_GST_LOG_RE = re.compile(
    r'^\d+:\d+:\d+\.\d+\s+\d+\s+0x[0-9a-fA-F]+\s+'
    r'(ERROR|WARNING|WARN|INFO|DEBUG|LOG|TRACE|MEMDUMP|FIXME)\s+'
    r'(\S+)\s+\S+\s+(.*)',
)


def _extract_error_for_test_case(use_case_name: str, max_lines: int = 20) -> str:
    """Return error text for a failed test case by scanning log files.

    Priority:
    1. GStreamer ERROR lines from the *_gst.log file (written via GST_DEBUG_FILE)
    2. The ----- ERROR LOGS ----- section in the framework .log file
    """
    # ── 1. GStreamer debug file ──────────────────────────────────────────
    for item in sorted(os.listdir(SCRIPT_DIR)):
        item_path = os.path.join(SCRIPT_DIR, item)
        if not (os.path.isdir(item_path) and item.startswith("gst-ai")):
            continue
        for fname in sorted(os.listdir(item_path)):
            if not fname.endswith("_gst.log"):
                continue
            # tc_name: strip the "_gst.log" suffix (8 chars)
            tc_name = fname[:-8]
            if use_case_name not in tc_name and tc_name not in use_case_name:
                continue
            fpath = os.path.join(item_path, fname)
            try:
                error_lines = []
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line_s = line.strip()
                        if not line_s:
                            continue
                        gst_m = _GST_LOG_RE.match(line_s)
                        if gst_m and gst_m.group(1) == "ERROR":
                            category = gst_m.group(2)
                            msg = gst_m.group(3)
                            error_lines.append(f"[{category}] {msg}")
                            if len(error_lines) >= max_lines:
                                break
                if error_lines:
                    return "\n".join(error_lines)
            except Exception:
                continue

    # ── 2. Framework log file ERROR LOGS section ─────────────────────────
    for item in sorted(os.listdir(SCRIPT_DIR)):
        item_path = os.path.join(SCRIPT_DIR, item)
        if not (os.path.isdir(item_path) and item.startswith("gst-ai")):
            continue
        for fname in sorted(os.listdir(item_path)):
            if not fname.endswith(".log") or fname.endswith("_gst.log"):
                continue
            tc_name = fname[:-4]
            if use_case_name not in tc_name and tc_name not in use_case_name:
                continue
            fpath = os.path.join(item_path, fname)
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                if "----- ERROR LOGS -----" in content:
                    err_section = content.split("----- ERROR LOGS -----", 1)[-1]
                    if "=" * 10 in err_section:
                        err_section = err_section.split("=" * 10, 1)[0]
                    err_text = err_section.strip()
                    if err_text and err_text not in ("No ERROR logs found", "No STDERR output"):
                        return err_text[:500]
            except Exception:
                continue

    return ""


def get_status_results():
    """Read and parse status.json for test results.

    Failed test cases that have no error snippet are enriched by reading
    ERROR lines from the corresponding *_gst.log (GStreamer debug) file or
    the framework log file's ERROR LOGS section.
    """
    try:
        if os.path.isfile(STATUS_FILE):
            with open(STATUS_FILE, "r") as f:
                data = json.load(f)
            if not isinstance(data, list):
                return []
            # Enrich failed entries that have no error info
            for item in data:
                if item.get("status") != "WORKING" and not item.get("error"):
                    uc_name = item.get("use_case_name", "")
                    if uc_name:
                        err = _extract_error_for_test_case(uc_name)
                        if err:
                            item["error"] = err
            return data
    except Exception:
        pass
    return []


def _parse_log_file_errors(fpath, dir_name, fname, logs, lines):
    """Read one log file and append ERROR/CRITICAL entries to logs. Returns True if cap reached."""
    try:
        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
            for line_num, line in enumerate(f, 1):
                line_stripped = line.strip()
                if not line_stripped:
                    continue
                category = ""
                extra = {}
                gst_m = _GST_LOG_RE.match(line_stripped)
                if gst_m:
                    gst_lvl = gst_m.group(1)
                    # Only ERROR — skip WARNING, INFO, DEBUG, LOG, TRACE, MEMDUMP
                    if gst_lvl != "ERROR":
                        continue
                    level = "ERROR"
                    category = gst_m.group(2)
                    msg_text = gst_m.group(3)
                    display_msg = f"[{category}] {msg_text}" if category else msg_text
                    extra = {"category": category}
                else:
                    # Plain / framework log lines — only ERROR and CRITICAL
                    if any(k in line_stripped for k in
                           ["ERROR", "CRITICAL", "FATAL", "Segmentation fault",
                            "Aborted", "core dumped"]):
                        level = "ERROR"
                    else:
                        continue  # skip everything else
                    display_msg = line_stripped
                entry = {"app": dir_name, "file": fname, "line": line_num,
                         "level": level, "message": display_msg}
                if extra:
                    entry.update(extra)
                logs.append(entry)
                if len(logs) >= lines:
                    return True  # cap reached
    except Exception:
        pass
    return False


def get_app_logs(app_name=None, severity=None, lines=50000):
    """Return ERROR/WARNING/CRITICAL/INFO log entries from the in-memory cache.

    Logs are captured at execution time (after each test case completes) and
    stored in _LOG_CACHE.  This function returns them instantly — no file I/O.

    Each test case gets up to _MAX_LOG_ENTRIES_PER_TC entries in the response,
    ensuring all test cases are represented (not starved by a global cap).

    The response format matches what the UI expects:
      [{app, file, level, message, line, category}, ...]

    Parameters:
      app_name — filter to a single application (optional)
      severity — filter by level: "ERROR", "WARNING", "WARN", "INFO", or "ALL" (default)
      lines    — maximum total entries to return (default 50000, high to avoid starving)
    """
    _MAX_LOG_ENTRIES_PER_TC = 2000  # Per test case cap to keep response bounded

    result: list = []

    with _LOG_CACHE_LOCK:
        if not _LOG_CACHE:
            return result

        # Determine which apps to include
        if app_name:
            apps_to_scan = {app_name: _LOG_CACHE[app_name]} if app_name in _LOG_CACHE else {}
        else:
            apps_to_scan = dict(_LOG_CACHE)

    # Build flat list outside the lock (snapshot already taken)
    # Each test case contributes up to _MAX_LOG_ENTRIES_PER_TC entries,
    # prioritized: ERROR/CRITICAL first, then WARN/WARNING, then INFO.
    for app, test_cases in sorted(apps_to_scan.items()):
        for tc_name, entries in sorted(test_cases.items()):
            # Split entries by priority level
            errors = []
            warnings = []
            infos = []
            for entry in entries:
                level = entry.get("level", "")
                # Apply severity filter
                if severity and severity != "ALL":
                    if level != severity:
                        continue
                if level in ("ERROR", "CRITICAL"):
                    errors.append(entry)
                elif level in ("WARNING", "WARN"):
                    warnings.append(entry)
                elif level == "INFO":
                    infos.append(entry)
                # Skip DEBUG/LOG/TRACE — not important

            # Build prioritized list for this test case:
            # All errors, then warnings, then INFO (up to per-TC cap)
            tc_entries = []
            remaining = _MAX_LOG_ENTRIES_PER_TC

            # Priority 1: ERROR/CRITICAL (all of them)
            for e in errors[:remaining]:
                tc_entries.append(e)
            remaining -= len(tc_entries)

            # Priority 2: WARN/WARNING
            if remaining > 0:
                for e in warnings[:remaining]:
                    tc_entries.append(e)
                remaining -= min(len(warnings), remaining + len(tc_entries) - len(errors))
                remaining = _MAX_LOG_ENTRIES_PER_TC - len(tc_entries)

            # Priority 3: INFO
            if remaining > 0:
                for e in infos[:remaining]:
                    tc_entries.append(e)

            # Add to result
            for entry in tc_entries:
                result.append({
                    "app": app,
                    "file": tc_name,  # UI groups by "file" field
                    "level": entry.get("level", "ERROR"),
                    "message": entry.get("message", ""),
                    "line": entry.get("line", 0),
                    "category": entry.get("category", ""),
                })
                if len(result) >= lines:
                    return result

    return result


def generate_report():
    """Generate an executive report with test results, FPS data, and device info."""
    report = {
        "title": "SampleX — Test Execution Report",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "device_info": {},
        "summary": {},
        "applications": [],
    }

    # Device info
    try:
        info = get_device_info()
        report["device_info"] = {
            "machine": info.get("soc_machine", "N/A"),
            "soc_id": info.get("soc_id", "N/A"),
            "soc_name": info.get("soc_name", "N/A"),
            "hostname": info.get("hostname", "N/A"),
            "ip_address": info.get("ip_address", "N/A"),
            "kernel": info.get("kernel", "N/A"),
            "cpu": info.get("cpu", "N/A"),
            "memory_total": info.get("memory_total", "N/A"),
            "disk_total": info.get("disk_total", "N/A"),
        }
    except Exception:
        report["device_info"] = {"machine": "N/A"}

    # Test results from status.json
    status_results = get_status_results()
    total = len(status_results)
    passed = sum(1 for r in status_results if r.get("status") == "WORKING")
    failed = total - passed
    pass_rate = round((passed / total) * 100, 1) if total > 0 else 0

    report["summary"] = {
        "total_test_cases": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": pass_rate,
    }

    # Parse log files for FPS data and organize by app > test case
    app_data = {}  # {app_name: {test_case: {fps, status, error, command, ...}}}

    # First, organize status results by use_case_name
    status_by_name = {}
    for r in status_results:
        status_by_name[r.get("use_case_name", "")] = r

    # Scan log directories
    for item in sorted(os.listdir(SCRIPT_DIR)):
        item_path = os.path.join(SCRIPT_DIR, item)
        if os.path.isdir(item_path) and item.startswith("gst-ai"):
            app_name = item
            if app_name not in app_data:
                app_data[app_name] = []

            for fname in sorted(os.listdir(item_path)):
                if not fname.endswith(".log"):
                    continue
                # Skip GStreamer debug log files — they are not test case
                # entries; FPS data is extracted from them via the fallback
                # lookup below when processing the corresponding framework log.
                if fname.endswith("_gst.log"):
                    continue
                fpath = os.path.join(item_path, fname)

                # Derive test case name
                tc_name = fname
                if tc_name.endswith(".log"):
                    tc_name = tc_name[:-4]
                if tc_name.startswith(app_name + "_"):
                    tc_name = tc_name[len(app_name) + 1:]

                # Parse log file for FPS and metadata
                tc_info = {
                    "test_case": tc_name,
                    "file": fname,
                    "command": "",
                    "start_time": "",
                    "end_time": "",
                    "duration": "",
                    "fps_avg": None,
                    "fps_min": None,
                    "fps_max": None,
                    "fps_samples": 0,
                    "status": "UNKNOWN",
                    "error_logs": "",
                }

                try:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()

                    # Parse sections from framework .log file
                    for line in content.splitlines():
                        line_s = line.strip()
                        if line_s.startswith("Command"):
                            tc_info["command"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("Start Time"):
                            tc_info["start_time"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("End Time"):
                            tc_info["end_time"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("Max Duration"):
                            tc_info["duration"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("Average FPS"):
                            try:
                                tc_info["fps_avg"] = round(float(line_s.split(":", 1)[-1].strip()), 3)
                            except (ValueError, IndexError):
                                pass
                        elif line_s.startswith("Min FPS"):
                            try:
                                tc_info["fps_min"] = round(float(line_s.split(":", 1)[-1].strip()), 3)
                            except (ValueError, IndexError):
                                pass
                        elif line_s.startswith("Max FPS"):
                            try:
                                tc_info["fps_max"] = round(float(line_s.split(":", 1)[-1].strip()), 3)
                            except (ValueError, IndexError):
                                pass
                        elif line_s.startswith("FPS Samples"):
                            try:
                                tc_info["fps_samples"] = int(line_s.split(":", 1)[-1].strip())
                            except (ValueError, IndexError):
                                pass

                    # If FPS not found in framework log summary, try raw
                    # measurement lines from the corresponding *_gst.log file.
                    # The _gst.log file is created by GST_DEBUG_FILE redirection
                    # and contains fpsdisplaysink measurement lines like:
                    #   "...fps:7.724595 droprate:0.000000 avg-fps:8.350973"
                    if tc_info["fps_avg"] is None:
                        # Derive _gst.log path: framework log "foo.log" → "foo_gst.log"
                        gst_log_path = os.path.join(item_path, fname.replace(".log", "_gst.log"))
                        # If direct derivation doesn't exist, search for a
                        # matching _gst.log file by test case name substring
                        if not os.path.isfile(gst_log_path):
                            base_name = fname[:-4]  # strip ".log"
                            for gst_candidate in os.listdir(item_path):
                                if gst_candidate.endswith("_gst.log") and base_name in gst_candidate:
                                    gst_log_path = os.path.join(item_path, gst_candidate)
                                    break
                                elif gst_candidate.endswith("_gst.log") and tc_name in gst_candidate:
                                    gst_log_path = os.path.join(item_path, gst_candidate)
                                    break
                        if os.path.isfile(gst_log_path):
                            # Parse FPS from GStreamer fpsdisplaysink measurement lines:
                            # "fpsdisplaysink.c:381:display_current_fps:<fpsdisplaysink> Signaling measurements: fps:30.303 droprate:0.000 avg-fps:29.968"
                            # NOTE: With GST_DEBUG=6, files can be 50-200MB.
                            # FPS lines are spread throughout (~1/sec), so we
                            # read from the START and stop after 100 samples.
                            _fps_re = re.compile(
                                r'fps:([\d.]+)\s+droprate:[\d.]+\s+avg-fps:([\d.]+)',
                            )
                            fps_instant_list = []  # instantaneous fps values (for min/max)
                            fps_avg_list = []      # avg-fps values (for average)
                            try:
                                with open(gst_log_path, "r", encoding="utf-8", errors="replace") as gf:
                                    for gline in gf:
                                        if len(fps_avg_list) >= 100:
                                            break
                                        m = _fps_re.search(gline)
                                        if m:
                                            try:
                                                fps_instant_list.append(float(m.group(1)))
                                                fps_avg_list.append(float(m.group(2)))
                                            except ValueError:
                                                pass
                            except Exception:
                                pass
                            if fps_avg_list:
                                # Use avg-fps for the average, instantaneous fps for min/max
                                tc_info["fps_avg"] = round(
                                    sum(fps_avg_list) / len(fps_avg_list), 3
                                )
                                tc_info["fps_min"] = round(min(fps_instant_list), 3) if fps_instant_list else tc_info["fps_avg"]
                                tc_info["fps_max"] = round(max(fps_instant_list), 3) if fps_instant_list else tc_info["fps_avg"]
                                tc_info["fps_samples"] = len(fps_avg_list)

                    # Extract error logs section
                    if "----- ERROR LOGS -----" in content:
                        err_section = content.split("----- ERROR LOGS -----", 1)[-1]
                        # Take until next separator
                        if "=" * 10 in err_section:
                            err_section = err_section.split("=" * 10, 1)[0]
                        err_text = err_section.strip()
                        if err_text and err_text != "No ERROR logs found" and err_text != "No STDERR output":
                            tc_info["error_logs"] = err_text[:500]  # Limit size

                except Exception:
                    pass

                # Match with status results
                # The use_case_name in status.json might match the test case
                # Try matching by partial name
                matched = False
                for uc_name, uc_data in status_by_name.items():
                    if tc_name in uc_name or uc_name in tc_name or fname[:-4] in uc_name:
                        tc_info["status"] = uc_data.get("status", "UNKNOWN")
                        if uc_data.get("error") and not tc_info["error_logs"]:
                            tc_info["error_logs"] = uc_data["error"][:500]
                        matched = True
                        break

                if not matched:
                    # Infer from error logs presence
                    if tc_info["error_logs"]:
                        tc_info["status"] = "NOT WORKING"
                    elif tc_info["end_time"]:
                        tc_info["status"] = "WORKING"

                app_data[app_name].append(tc_info)

    # Build applications list
    for app_name in sorted(app_data.keys()):
        test_cases = app_data[app_name]
        app_passed = sum(1 for tc in test_cases if tc["status"] == "WORKING")
        app_total = len(test_cases)
        report["applications"].append({
            "name": app_name,
            "total_test_cases": app_total,
            "passed": app_passed,
            "failed": app_total - app_passed,
            "test_cases": test_cases,
        })

    return report


def generate_report_html(report):
    """Generate a standalone HTML report for export/printing."""
    device = report.get("device_info", {})
    summary = report.get("summary", {})
    apps = report.get("applications", [])

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<title>SampleX Report — {report.get('generated_at','')}</title>
<style>
body{{font-family:'Segoe UI',Roboto,sans-serif;margin:0;padding:20px 40px;background:#fff;color:#1a1a1a;font-size:13px;line-height:1.6}}
h1{{color:#0078d4;font-size:24px;margin-bottom:4px}}
h2{{color:#333;font-size:16px;margin-top:28px;margin-bottom:10px;border-bottom:2px solid #0078d4;padding-bottom:4px}}
h3{{color:#0078d4;font-size:13px;margin:16px 0 6px 0}}
.subtitle{{color:#666;font-size:12px;margin-bottom:20px}}
.meta-grid{{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-bottom:20px}}
.meta-item{{background:#f5f7fa;border:1px solid #e0e4e8;border-radius:6px;padding:8px 12px}}
.meta-label{{font-size:10px;color:#666;text-transform:uppercase;letter-spacing:.5px}}
.meta-value{{font-size:13px;font-weight:600;color:#1a1a1a;font-family:'Consolas',monospace}}
.summary-cards{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}}
.summary-card{{text-align:center;padding:16px;border-radius:8px;border:1px solid #e0e4e8}}
.summary-card.total{{background:#e3f2fd}}
.summary-card.pass{{background:#e8f5e9}}
.summary-card.fail{{background:#ffebee}}
.summary-card.rate{{background:#fff8e1}}
.summary-value{{font-size:28px;font-weight:700}}
.summary-card.total .summary-value{{color:#1565c0}}
.summary-card.pass .summary-value{{color:#2e7d32}}
.summary-card.fail .summary-value{{color:#c62828}}
.summary-card.rate .summary-value{{color:#f57f17}}
.summary-label{{font-size:10px;text-transform:uppercase;color:#666;margin-top:4px}}
table{{width:100%;border-collapse:collapse;font-size:12px;margin:8px 0}}
th{{background:#f0f4f8;padding:8px 10px;text-align:left;border:1px solid #e0e4e8;font-size:10px;text-transform:uppercase;color:#555}}
td{{padding:6px 10px;border:1px solid #e0e4e8;font-family:'Consolas',monospace;font-size:11px}}
tr:nth-child(even){{background:#fafbfc}}
.status-pass{{color:#2e7d32;font-weight:700}}
.status-fail{{color:#c62828;font-weight:700}}
.error-box{{background:#fff5f5;border:1px solid #ffcdd2;border-radius:4px;padding:6px 10px;font-size:10px;font-family:'Consolas',monospace;color:#c62828;margin:4px 0;white-space:pre-wrap;word-break:break-all;max-height:80px;overflow:hidden}}
.app-section{{margin:20px 0;page-break-inside:avoid}}
.app-header{{background:#f0f4f8;padding:10px 14px;border-radius:6px;display:flex;align-items:center;justify-content:space-between;border:1px solid #e0e4e8}}
.app-name{{font-weight:700;color:#0078d4;font-size:14px}}
.app-stats{{font-size:11px;color:#666}}
.fps-value{{color:#1565c0;font-weight:600}}
.no-fps{{color:#999;font-style:italic}}
.footer{{margin-top:30px;padding-top:12px;border-top:1px solid #e0e4e8;font-size:10px;color:#999;text-align:center}}
@media print{{body{{padding:10px 20px}}h1{{font-size:20px}}.app-section{{page-break-inside:avoid}}}}
</style>
</head>
<body>
<h1>SampleX — Test Execution Report</h1>
<div class="subtitle">Generated: {report.get('generated_at','')} | Machine: {device.get('machine','N/A')}</div>

<h2>Device Information</h2>
<div class="meta-grid">
<div class="meta-item"><div class="meta-label">Machine</div><div class="meta-value">{device.get('machine','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">SOC ID</div><div class="meta-value">{device.get('soc_id','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">SOC Name</div><div class="meta-value">{device.get('soc_name','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">Hostname</div><div class="meta-value">{device.get('hostname','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">IP Address</div><div class="meta-value">{device.get('ip_address','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">CPU</div><div class="meta-value">{device.get('cpu','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">Memory</div><div class="meta-value">{device.get('memory_total','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">Disk</div><div class="meta-value">{device.get('disk_total','N/A')}</div></div>
<div class="meta-item"><div class="meta-label">Kernel</div><div class="meta-value">{device.get('kernel','N/A')[:60]}</div></div>
</div>

<h2>Executive Summary</h2>
<div class="summary-cards">
<div class="summary-card total"><div class="summary-value">{summary.get('total_test_cases',0)}</div><div class="summary-label">Total Tests</div></div>
<div class="summary-card pass"><div class="summary-value">{summary.get('passed',0)}</div><div class="summary-label">Passed</div></div>
<div class="summary-card fail"><div class="summary-value">{summary.get('failed',0)}</div><div class="summary-label">Failed</div></div>
<div class="summary-card rate"><div class="summary-value">{summary.get('pass_rate',0)}%</div><div class="summary-label">Pass Rate</div></div>
</div>

<h2>Application Results</h2>
"""

    for app in apps:
        app_name = app["name"]
        app_pass = app["passed"]
        app_fail = app["failed"]
        app_total = app["total_test_cases"]
        html += f"""<div class="app-section">
<div class="app-header">
<span class="app-name">{app_name}</span>
<span class="app-stats">{app_pass}/{app_total} passed | {app_fail} failed</span>
</div>
<table>
<tr><th>Test Case</th><th>Status</th><th>Avg FPS</th><th>FPS Range</th><th>Duration</th></tr>
"""
        for tc in app["test_cases"]:
            status_cls = "status-pass" if tc["status"] == "WORKING" else "status-fail"
            status_text = tc["status"]
            fps_text = (
                f'<span class="fps-value">{tc["fps_avg"]:.3f}</span>'
                f'<span style="font-size:9px;color:#888;margin-left:4px;">({tc["fps_samples"]} samples)</span>'
                if tc["fps_avg"] is not None else '<span class="no-fps">N/A</span>'
            )
            fps_range = f'{tc["fps_min"]:.3f} - {tc["fps_max"]:.3f}' if tc["fps_min"] is not None else "N/A"
            duration = tc.get("duration", "N/A")
            html += f'<tr><td>{tc["test_case"]}</td><td class="{status_cls}">{status_text}</td><td>{fps_text}</td><td>{fps_range}</td><td>{duration}</td></tr>\n'

            # Add error row if failed
            if tc["status"] != "WORKING" and tc.get("error_logs"):
                error_safe = tc["error_logs"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                html += f'<tr><td colspan="5"><div class="error-box">{error_safe}</div></td></tr>\n'

        html += "</table></div>\n"

    html += f"""
<div class="footer">
SampleX — Qualcomm AI Sample Apps Automation Tool | Report generated on {report.get('generated_at','')}
</div>
</body></html>"""

    return html


def get_log_files_list():
    """Get a list of all available log files organized by app."""
    result = {}
    try:
        for item in sorted(os.listdir(SCRIPT_DIR)):
            item_path = os.path.join(SCRIPT_DIR, item)
            if os.path.isdir(item_path) and item.startswith("gst-ai"):
                log_files = []
                for fname in sorted(os.listdir(item_path)):
                    if fname.endswith(".log"):
                        fpath = os.path.join(item_path, fname)
                        size = os.path.getsize(fpath)
                        log_files.append({"name": fname, "size": size})
                if log_files:
                    result[item] = log_files
    except Exception:
        pass
    return result


# ─── Results History Management (Last 5 Runs) ─────────────────────────────────
RESULTS_HISTORY_DIR = os.path.join(SCRIPT_DIR, "results_history")
os.makedirs(RESULTS_HISTORY_DIR, exist_ok=True)
MAX_HISTORY_RUNS = 5


def save_results_to_history():
    """Save current status.json to history after a run completes. Keeps last 5 runs."""
    if not os.path.isfile(STATUS_FILE):
        return
    try:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        history_file = os.path.join(RESULTS_HISTORY_DIR, f"status_{timestamp}.json")
        shutil.copy2(STATUS_FILE, history_file)
        # Clean up old history files, keep only last MAX_HISTORY_RUNS
        history_files = sorted(glob.glob(os.path.join(RESULTS_HISTORY_DIR, "status_*.json")))
        while len(history_files) > MAX_HISTORY_RUNS:
            os.remove(history_files.pop(0))
    except Exception:
        pass


def get_results_history_list():
    """Get list of available historical runs with metadata."""
    history = []
    try:
        files = sorted(glob.glob(os.path.join(RESULTS_HISTORY_DIR, "status_*.json")), reverse=True)
        for fpath in files[:MAX_HISTORY_RUNS]:
            fname = os.path.basename(fpath)
            # Parse timestamp from filename: status_YYYYMMDD_HHMMSS.json
            ts_str = fname.replace("status_", "").replace(".json", "")
            try:
                dt = datetime.strptime(ts_str, "%Y%m%d_%H%M%S")
                display_time = dt.strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                display_time = ts_str
            # Read summary info
            try:
                with open(fpath, "r") as f:
                    data = json.load(f)
                total = len(data) if isinstance(data, list) else 0
                passed = sum(1 for r in data if r.get("status") == "WORKING") if isinstance(data, list) else 0
            except Exception:
                total = 0
                passed = 0
            history.append({
                "filename": fname,
                "timestamp": ts_str,
                "display_time": display_time,
                "total": total,
                "passed": passed,
                "failed": total - passed,
            })
    except Exception:
        pass
    return history


def get_history_results(timestamp):
    """Get results from a specific historical run."""
    history_file = os.path.join(RESULTS_HISTORY_DIR, f"status_{timestamp}.json")
    if not os.path.isfile(history_file):
        return []
    try:
        with open(history_file, "r") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def generate_report_from_data(status_results):
    """Generate a report from given status data (for historical runs).

    Unlike generate_report() which scans log files directly, this function
    starts from status.json data but ALSO tries to enrich FPS data from
    the framework log files on disk (if they still exist).
    """
    report = {
        "title": "SampleX — Test Execution Report",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "device_info": {},
        "summary": {},
        "applications": [],
    }
    try:
        info = get_device_info()
        report["device_info"] = {
            "machine": info.get("soc_machine", "N/A"),
            "soc_id": info.get("soc_id", "N/A"),
            "soc_name": info.get("soc_name", "N/A"),
            "hostname": info.get("hostname", "N/A"),
            "ip_address": info.get("ip_address", "N/A"),
            "kernel": info.get("kernel", "N/A"),
            "cpu": info.get("cpu", "N/A"),
            "memory_total": info.get("memory_total", "N/A"),
            "disk_total": info.get("disk_total", "N/A"),
        }
    except Exception:
        report["device_info"] = {"machine": "N/A"}

    total = len(status_results)
    passed = sum(1 for r in status_results if r.get("status") == "WORKING")
    failed = total - passed
    pass_rate = round((passed / total) * 100, 1) if total > 0 else 0
    report["summary"] = {
        "total_test_cases": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": pass_rate,
    }

    # Group by app name (derive from use_case_name)
    app_groups = {}
    for r in status_results:
        uc = r.get("use_case_name", "unknown")
        # Try to extract app name from use_case_name
        # e.g. "gst-ai-classification_primary_camera_dsp_tflite_waylandsink_1" -> "gst-ai-classification"
        parts = uc.split("_")
        app_name = parts[0] if parts else "unknown"
        # Reconstruct app name with hyphens (gst-ai-classification format)
        for i in range(1, len(parts)):
            candidate = "_".join(parts[:i+1])
            candidate_hyphen = candidate.replace("_", "-")
            if os.path.isdir(os.path.join(SCRIPT_DIR, candidate_hyphen)):
                app_name = candidate_hyphen
                break
        if app_name not in app_groups:
            app_groups[app_name] = []

        # Try to enrich FPS data from framework log file on disk
        tc_info = {
            "test_case": uc,
            "file": "",
            "command": "",
            "start_time": "",
            "end_time": "",
            "duration": "",
            "fps_avg": None,
            "fps_min": None,
            "fps_max": None,
            "fps_samples": 0,
            "status": r.get("status", "UNKNOWN"),
            "error_logs": r.get("error", ""),
        }

        # Search for matching log file on disk to extract FPS
        app_dir = os.path.join(SCRIPT_DIR, app_name)
        if os.path.isdir(app_dir):
            for fname in os.listdir(app_dir):
                if not fname.endswith(".log") or fname.endswith("_gst.log"):
                    continue
                # Match by use_case_name
                tc_name = fname[:-4]
                if uc not in tc_name and tc_name not in uc:
                    continue
                fpath = os.path.join(app_dir, fname)
                tc_info["file"] = fname
                try:
                    with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    for line in content.splitlines():
                        line_s = line.strip()
                        if line_s.startswith("Command"):
                            tc_info["command"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("Start Time"):
                            tc_info["start_time"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("End Time"):
                            tc_info["end_time"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("Max Duration"):
                            tc_info["duration"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        elif line_s.startswith("Average FPS"):
                            try:
                                tc_info["fps_avg"] = round(float(line_s.split(":", 1)[-1].strip()), 3)
                            except (ValueError, IndexError):
                                pass
                        elif line_s.startswith("Min FPS"):
                            try:
                                tc_info["fps_min"] = round(float(line_s.split(":", 1)[-1].strip()), 3)
                            except (ValueError, IndexError):
                                pass
                        elif line_s.startswith("Max FPS"):
                            try:
                                tc_info["fps_max"] = round(float(line_s.split(":", 1)[-1].strip()), 3)
                            except (ValueError, IndexError):
                                pass
                        elif line_s.startswith("FPS Samples"):
                            try:
                                tc_info["fps_samples"] = int(line_s.split(":", 1)[-1].strip())
                            except (ValueError, IndexError):
                                pass
                except Exception:
                    pass

                # If FPS still not found, try _gst.log fallback
                if tc_info["fps_avg"] is None:
                    gst_log_path = os.path.join(app_dir, fname.replace(".log", "_gst.log"))
                    if os.path.isfile(gst_log_path):
                        _fps_re = re.compile(r'fps:([\d.]+)\s+droprate:[\d.]+\s+avg-fps:([\d.]+)')
                        fps_instant_list = []
                        fps_avg_list = []
                        try:
                            with open(gst_log_path, "r", encoding="utf-8", errors="replace") as gf:
                                for gline in gf:
                                    if len(fps_avg_list) >= 100:
                                        break
                                    m = _fps_re.search(gline)
                                    if m:
                                        try:
                                            fps_instant_list.append(float(m.group(1)))
                                            fps_avg_list.append(float(m.group(2)))
                                        except ValueError:
                                            pass
                        except Exception:
                            pass
                        if fps_avg_list:
                            tc_info["fps_avg"] = round(sum(fps_avg_list) / len(fps_avg_list), 3)
                            tc_info["fps_min"] = round(min(fps_instant_list), 3) if fps_instant_list else tc_info["fps_avg"]
                            tc_info["fps_max"] = round(max(fps_instant_list), 3) if fps_instant_list else tc_info["fps_avg"]
                            tc_info["fps_samples"] = len(fps_avg_list)
                break  # Found matching log file

        app_groups[app_name].append(tc_info)

    for app_name in sorted(app_groups.keys()):
        tcs = app_groups[app_name]
        app_passed = sum(1 for tc in tcs if tc["status"] == "WORKING")
        report["applications"].append({
            "name": app_name,
            "total_test_cases": len(tcs),
            "passed": app_passed,
            "failed": len(tcs) - app_passed,
            "test_cases": tcs,
        })

    return report


def generate_csv_report(status_results):
    """Generate CSV report from status results data."""
    output = io.StringIO()
    writer = csv.writer(output)
    # Header
    writer.writerow(["#", "Use Case Name", "Status", "Error Details"])
    for idx, item in enumerate(status_results, 1):
        writer.writerow([
            idx,
            item.get("use_case_name", ""),
            item.get("status", "UNKNOWN"),
            item.get("error", "")[:200],  # Limit error text for CSV
        ])
    return output.getvalue()


# ─── QGenie AI Failure Analysis ───────────────────────────────────────────────
def analyze_failure_with_qgenie(use_case_name, error_logs, command="", device_info=None):
    """
    Send failure logs to QGenie API for AI-powered root cause analysis.
    Uses OpenAI-compatible chat completion format (works with most AI gateways).
    Returns dict with 'analysis' text or 'error' message.
    """
    if not QGENIE_API_URL:
        return {
            "error": "QGenie API not configured. Set QGENIE_API_URL environment variable.",
            "config_help": (
                "To configure QGenie, set these environment variables before starting the server:\n"
                "  export QGENIE_API_URL='https://your-ai-gateway.example.com/v1/chat/completions'\n"
                "  export QGENIE_API_KEY='your-api-key'\n"
                "  export QGENIE_MODEL='model-name'  # optional, depends on your endpoint"
            ),
        }

    # Build context-rich prompt
    device_ctx = ""
    if device_info:
        device_ctx = (
            f"\nDevice Info:\n"
            f"  - Machine: {device_info.get('soc_machine', 'N/A')}\n"
            f"  - SOC: {device_info.get('soc_name', 'N/A')} (ID: {device_info.get('soc_id', 'N/A')})\n"
            f"  - Hostname: {device_info.get('hostname', 'N/A')}\n"
        )

    command_ctx = f"\nGStreamer Command:\n  {command}\n" if command else ""

    prompt = (
        f"You are an expert in Qualcomm AI/ML GStreamer pipeline debugging on embedded Linux devices.\n"
        f"A test case has failed. Analyze the error logs below and provide:\n"
        f"1. **Root Cause Analysis** — What went wrong and why\n"
        f"2. **Recommended Solutions** — Actionable steps to fix the issue\n"
        f"3. **Additional Checks** — Diagnostic commands or things to verify\n"
        f"\n"
        f"Test Case: {use_case_name}\n"
        f"{device_ctx}"
        f"{command_ctx}"
        f"\n----- ERROR LOGS -----\n"
        f"{error_logs}\n"
        f"----- END LOGS -----\n"
        f"\nProvide a clear, structured analysis with specific solutions."
    )

    # Construct OpenAI-compatible request payload
    request_body = {
        "messages": [
            {"role": "system", "content": "You are QGenie, an AI assistant specialized in debugging Qualcomm GStreamer AI pipeline failures on embedded devices. Provide concise, actionable root cause analysis and solutions."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 1500,
    }
    if QGENIE_MODEL:
        request_body["model"] = QGENIE_MODEL

    # Make HTTP request using urllib (standard library only)
    try:
        req_data = json.dumps(request_body).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if QGENIE_API_KEY:
            headers["Authorization"] = f"Bearer {QGENIE_API_KEY}"

        req = urllib.request.Request(
            QGENIE_API_URL,
            data=req_data,
            headers=headers,
            method="POST",
        )

        # Build opener with proxy support (ensures env vars are picked up)
        proxy_handler = urllib.request.ProxyHandler()  # reads http_proxy/https_proxy env vars
        opener = urllib.request.build_opener(proxy_handler)

        with opener.open(req, timeout=60) as response:
            resp_data = json.loads(response.read().decode("utf-8"))

        # Parse OpenAI-compatible response
        if "choices" in resp_data and len(resp_data["choices"]) > 0:
            choice = resp_data["choices"][0]
            if "message" in choice:
                analysis_text = choice["message"].get("content", "")
            elif "text" in choice:
                analysis_text = choice["text"]
            else:
                analysis_text = str(choice)
        elif "response" in resp_data:
            # Some APIs return a simple 'response' field
            analysis_text = resp_data["response"]
        elif "content" in resp_data:
            analysis_text = resp_data["content"]
        else:
            # Fallback: return the whole response as text
            analysis_text = json.dumps(resp_data, indent=2)

        return {
            "analysis": analysis_text,
            "use_case": use_case_name,
            "model": resp_data.get("model", QGENIE_MODEL or "unknown"),
            "tokens_used": resp_data.get("usage", {}),
        }

    except urllib.error.HTTPError as e:
        error_body = ""
        try:
            error_body = e.read().decode("utf-8")[:500]
        except Exception:
            pass
        return {"error": f"QGenie API returned HTTP {e.code}: {e.reason}\n{error_body}"}
    except urllib.error.URLError as e:
        return {"error": f"Failed to connect to QGenie API: {e.reason}"}
    except Exception as e:
        return {"error": f"QGenie analysis failed: {str(e)}"}


def get_failure_context(use_case_name):
    """
    Gather full error context for a failed test case by searching log files.
    Returns dict with error_logs, command, and device info.
    """
    context = {"error_logs": "", "command": "", "device_info": {}}

    # Get device info
    try:
        context["device_info"] = get_device_info()
    except Exception:
        pass

    # Search status.json for the error
    status_results = get_status_results()
    for r in status_results:
        if r.get("use_case_name", "") == use_case_name:
            if r.get("error"):
                context["error_logs"] = r["error"]
            break

    # Search log files for more detailed error info
    for item in sorted(os.listdir(SCRIPT_DIR)):
        item_path = os.path.join(SCRIPT_DIR, item)
        if not (os.path.isdir(item_path) and item.startswith("gst-ai")):
            continue
        for fname in sorted(os.listdir(item_path)):
            if not fname.endswith(".log"):
                continue
            # Check if this log file matches the use_case_name
            tc_name = fname[:-4]  # remove .log
            if use_case_name not in tc_name and tc_name not in use_case_name:
                continue
            fpath = os.path.join(item_path, fname)
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                # Extract command
                for line in content.splitlines():
                    line_s = line.strip()
                    if line_s.startswith("Command"):
                        context["command"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else ""
                        break
                # Extract error logs section (more detailed than status.json)
                if "----- ERROR LOGS -----" in content:
                    err_section = content.split("----- ERROR LOGS -----", 1)[-1]
                    if "=" * 10 in err_section:
                        err_section = err_section.split("=" * 10, 1)[0]
                    err_text = err_section.strip()
                    if err_text and err_text != "No ERROR logs found" and err_text != "No STDERR output":
                        # Use the more detailed log file version
                        context["error_logs"] = err_text[:3000]
            except Exception:
                continue
            break  # Found the matching log file
        if context["command"]:
            break  # Already found

    return context


# ─── FPS Diagnostic Endpoint ──────────────────────────────────────────────────
def get_fps_diagnostic():
    """Diagnostic endpoint to help debug why FPS shows N/A.

    Inspects all app directories for:
    1. Framework .log files — checks if they have "Average FPS" or "FPS DATA" sections
    2. *_gst.log files — checks if they exist and contain fpsdisplaysink lines
    3. Reports the GST_DEBUG_LEVEL from config.py

    Returns a structured JSON showing the state of each test case's FPS data.
    Access via: GET /api/fps_debug
    """
    import framework.config as fc

    result = {
        "description": "FPS diagnostic — shows why FPS data may be N/A",
        "config": {
            "GST_DEBUG_LEVEL": getattr(fc, "GST_DEBUG_LEVEL", "unknown"),
            "DURATION": getattr(fc, "DURATION", "unknown"),
        },
        "apps": {},
        "summary": {
            "total_log_files": 0,
            "logs_with_fps_data": 0,
            "logs_missing_fps_section": 0,
            "logs_with_no_fps_detected": 0,
            "gst_log_files_found": 0,
            "gst_logs_with_fps_lines": 0,
        },
    }

    _fps_re = re.compile(r'fps:([\d.]+)\s+droprate:[\d.]+\s+avg-fps:([\d.]+)')

    for item in sorted(os.listdir(SCRIPT_DIR)):
        item_path = os.path.join(SCRIPT_DIR, item)
        if not (os.path.isdir(item_path) and item.startswith("gst-ai")):
            continue

        app_info = {"test_cases": []}

        for fname in sorted(os.listdir(item_path)):
            if not fname.endswith(".log") or fname.endswith("_gst.log"):
                continue

            fpath = os.path.join(item_path, fname)
            result["summary"]["total_log_files"] += 1

            tc_diag = {
                "file": fname,
                "size_bytes": os.path.getsize(fpath),
                "has_end_time": False,
                "has_fps_section": False,
                "fps_value": None,
                "fps_source_in_log": None,
                "gst_log_file": None,
                "gst_log_exists": False,
                "gst_log_size": 0,
                "gst_log_has_fps_lines": False,
                "gst_log_fps_count": 0,
                "diagnosis": "",
            }

            # Check framework log content
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()

                for line in content.splitlines():
                    line_s = line.strip()
                    if line_s.startswith("End Time"):
                        tc_diag["has_end_time"] = True
                    elif line_s.startswith("----- FPS DATA -----"):
                        tc_diag["has_fps_section"] = True
                    elif line_s.startswith("Average FPS"):
                        try:
                            val = float(line_s.split(":", 1)[-1].strip())
                            tc_diag["fps_value"] = val
                            result["summary"]["logs_with_fps_data"] += 1
                        except (ValueError, IndexError):
                            pass
                    elif line_s.startswith("FPS Source"):
                        tc_diag["fps_source_in_log"] = line_s.split(":", 1)[-1].strip() if ":" in line_s else None
            except Exception as e:
                tc_diag["diagnosis"] = f"Error reading log: {e}"

            # Check corresponding _gst.log
            gst_log_name = fname.replace(".log", "_gst.log")
            gst_log_path = os.path.join(item_path, gst_log_name)
            tc_diag["gst_log_file"] = gst_log_name

            if os.path.isfile(gst_log_path):
                tc_diag["gst_log_exists"] = True
                tc_diag["gst_log_size"] = os.path.getsize(gst_log_path)
                result["summary"]["gst_log_files_found"] += 1

                # Check for FPS lines (read first 5MB max, count matches)
                fps_count = 0
                try:
                    with open(gst_log_path, "r", encoding="utf-8", errors="replace") as gf:
                        bytes_read = 0
                        for gline in gf:
                            bytes_read += len(gline)
                            if bytes_read > 5 * 1024 * 1024:
                                break
                            if _fps_re.search(gline):
                                fps_count += 1
                                if fps_count >= 5:
                                    break  # Enough to confirm
                except Exception:
                    pass

                tc_diag["gst_log_fps_count"] = fps_count
                if fps_count > 0:
                    tc_diag["gst_log_has_fps_lines"] = True
                    result["summary"]["gst_logs_with_fps_lines"] += 1

            # Determine diagnosis
            if tc_diag["fps_value"] is not None:
                tc_diag["diagnosis"] = "OK — FPS data present in framework log"
            elif not tc_diag["has_end_time"]:
                tc_diag["diagnosis"] = "INCOMPLETE LOG — No 'End Time' found. Test may have crashed or old code was used (missing FPS extraction logic)"
                result["summary"]["logs_missing_fps_section"] += 1
            elif not tc_diag["has_fps_section"]:
                tc_diag["diagnosis"] = "NO FPS SECTION — Log completed but has no '----- FPS DATA -----' section. Old config.py version deployed?"
                result["summary"]["logs_missing_fps_section"] += 1
            elif tc_diag["gst_log_exists"] and tc_diag["gst_log_has_fps_lines"]:
                tc_diag["diagnosis"] = "BUG — GST log has FPS lines but framework log didn't extract them. Possible parsing issue."
            elif tc_diag["gst_log_exists"] and not tc_diag["gst_log_has_fps_lines"]:
                tc_diag["diagnosis"] = "NO FPS IN GST LOG — Pipeline may not use fpsdisplaysink, or app exited too quickly"
                result["summary"]["logs_with_no_fps_detected"] += 1
            elif not tc_diag["gst_log_exists"]:
                tc_diag["diagnosis"] = "NO GST LOG FILE — GST_DEBUG_FILE env var not set. Old config.py without this feature?"
                result["summary"]["logs_with_no_fps_detected"] += 1
            else:
                tc_diag["diagnosis"] = "UNKNOWN — Unable to determine cause"
                result["summary"]["logs_with_no_fps_detected"] += 1

            app_info["test_cases"].append(tc_diag)

        if app_info["test_cases"]:
            result["apps"][item] = app_info

    # Add recommendations
    s = result["summary"]
    recommendations = []
    if s["total_log_files"] == 0:
        recommendations.append("No log files found. Run tests first, then check this endpoint.")
    elif s["logs_missing_fps_section"] > 0:
        recommendations.append(
            f"{s['logs_missing_fps_section']}/{s['total_log_files']} logs are INCOMPLETE (no FPS section). "
            "This means the updated config.py was NOT used for these test runs. "
            "Re-deploy the code to the target and re-run tests."
        )
    if s["gst_log_files_found"] == 0 and s["total_log_files"] > 0:
        recommendations.append(
            "No *_gst.log files found. The GST_DEBUG_FILE feature is not active. "
            "Ensure the updated framework/config.py is deployed on the target device."
        )
    if s["gst_logs_with_fps_lines"] == 0 and s["gst_log_files_found"] > 0:
        recommendations.append(
            "GST log files exist but contain NO fpsdisplaysink lines. "
            "The pipelines may not include fpsdisplaysink, or tests ran too briefly for FPS output."
        )
    if s["logs_with_fps_data"] > 0:
        recommendations.append(
            f"{s['logs_with_fps_data']}/{s['total_log_files']} test cases have FPS data. "
            "The report should show these values. If still seeing N/A, try: /api/export_report?format=json"
        )
    result["recommendations"] = recommendations

    return result


# ─── HTTP Request Handler ──────────────────────────────────────────────────────
class AutomationHandler(http.server.BaseHTTPRequestHandler):

    def log_message(self, format, *args):
        pass

    def send_json(self, data, status=200):
        try:
            body = json.dumps(data, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def send_html(self, html, status=200):
        try:
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def handle_one_request(self):
        """Override to suppress connection errors that crash the server."""
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError, TimeoutError):
            pass
        except Exception:
            pass  # Never let a single request crash the server

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)
        if path == "/" or path == "/index.html":
            self.send_html(get_index_html())
        elif path == "/api/info":
            self.send_json(get_device_info())
        elif path == "/api/soc":
            self.send_json(get_soc_info())
        elif path == "/api/scripts":
            self.send_json(list_scripts())
        elif path == "/api/apps":
            self.send_json(get_app_names())
        elif path == "/api/log":
            n = int(params.get("lines", [1000])[0])
            self.send_json({"log": read_log(n)})
        elif path == "/api/status":
            self.send_json(get_status_results())
        elif path == "/api/progress":
            self.send_json(get_progress())
        elif path == "/api/app_logs":
            app = params.get("app", [None])[0]
            sev = params.get("severity", ["ALL"])[0]
            n = int(params.get("lines", [500])[0])
            self.send_json(get_app_logs(app_name=app, severity=sev, lines=n))
        elif path == "/api/log_files":
            self.send_json(get_log_files_list())
        elif path == "/api/export_report":
            fmt = params.get("format", ["html"])[0]
            run_ts = params.get("run", [""])[0]  # optional: historical run timestamp
            # Determine data source
            if run_ts:
                status_results = get_history_results(run_ts)
                if not status_results:
                    self.send_json({"error": f"No history found for run: {run_ts}"}, 404)
                    return
                report = generate_report_from_data(status_results)
            else:
                if fmt == "csv":
                    status_results = get_status_results()
                else:
                    report = generate_report()
            if fmt == "json":
                self.send_json(report)
            elif fmt == "csv":
                if not run_ts:
                    status_results = get_status_results()
                csv_data = generate_csv_report(status_results)
                body = csv_data.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", "attachment; filename=SampleX_Report.csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            else:
                html = generate_report_html(report)
                body = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Disposition", "inline; filename=SampleX_Report.html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        elif path == "/api/results_history":
            self.send_json(get_results_history_list())
        elif path == "/api/history_results":
            ts = params.get("run", [""])[0]
            if not ts:
                self.send_json({"error": "No run timestamp provided"}, 400)
                return
            data = get_history_results(ts)
            if not data:
                self.send_json({"error": f"No history found for run: {ts}"}, 404)
                return
            self.send_json(data)
        elif path == "/api/fps_debug":
            self.send_json(get_fps_diagnostic())
        elif path == "/api/check_internet":
            connected = check_internet_connectivity()
            self.send_json({"connected": connected})
        elif path == "/api/artifact_progress":
            self.send_json(get_artifact_state())
        elif path == "/api/run":
            cmd = params.get("cmd", [""])[0]
            if not cmd:
                self.send_json({"error": "No command provided"}, 400)
                return
            result = run_command(urllib.parse.unquote_plus(cmd))
            self.send_json(result)
        else:
            self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        try:
            payload = json.loads(body) if body else {}
        except json.JSONDecodeError:
            payload = {}

        if path == "/api/run":
            command = payload.get("command", "").strip()
            timeout = int(payload.get("timeout", 60))
            if not command:
                self.send_json({"error": "No command provided"}, 400)
                return
            result = run_command(command, timeout=timeout)
            self.send_json(result)
        elif path == "/api/run_script":
            script_name = payload.get("script", "").strip()
            if not script_name:
                self.send_json({"error": "No script name provided"}, 400)
                return
            script_path = os.path.join(AUTOMATION_SCRIPTS_DIR, script_name)
            if not os.path.isfile(script_path):
                self.send_json({"error": f"Script '{script_name}' not found"}, 404)
                return
            os.chmod(script_path, 0o755)
            result = run_command(f"bash {script_path}", timeout=120)
            self.send_json(result)
        elif path == "/api/save_script":
            name = payload.get("name", "").strip()
            content = payload.get("content", "")
            if not name:
                self.send_json({"error": "No script name provided"}, 400)
                return
            if "/" in name or "\\" in name or ".." in name:
                self.send_json({"error": "Invalid script name"}, 400)
                return
            script_path = os.path.join(AUTOMATION_SCRIPTS_DIR, name)
            with open(script_path, "w") as sf:
                sf.write(content)
            os.chmod(script_path, 0o755)
            self.send_json({"status": "saved", "path": script_path})
        elif path == "/api/run_app":
            app_name = payload.get("app_name", "").strip()
            if not app_name:
                self.send_json({"error": "No app name provided"}, 400)
                return
            # Check if already running
            prog = get_progress()
            if prog["running"]:
                self.send_json({"error": "A test is already running. Please wait for it to complete."}, 409)
                return
            # Reset and launch in background
            reset_progress()
            t = threading.Thread(target=run_single_app_background, args=(app_name,), daemon=True)
            t.start()
            self.send_json({"status": "started", "app_name": app_name, "message": f"Started running {app_name} in background. Poll /api/progress for updates."})
        elif path == "/api/run_all_apps":
            # Check if already running
            prog = get_progress()
            if prog["running"]:
                self.send_json({"error": "A test is already running. Please wait for it to complete."}, 409)
                return
            # Reset and launch in background
            reset_progress()
            t = threading.Thread(target=run_all_app_modules_background, daemon=True)
            t.start()
            self.send_json({"status": "started", "total_apps": 17, "message": "Started running all 17 apps in background. Poll /api/progress for updates."})
        elif path == "/api/stop_execution":
            prog = get_progress()
            if not prog["running"]:
                self.send_json({"status": "not_running", "message": "No execution is currently running."})
                return
            _request_stop()
            update_progress(message="Stop requested — will stop after current test case completes...")
            self.send_json({"status": "stopping", "message": "Stop signal sent. Execution will stop after the current test case completes."})
        elif path == "/api/analyze_failure":
            use_case = payload.get("use_case_name", "").strip()
            error_logs = payload.get("error_logs", "").strip()
            if not use_case:
                self.send_json({"error": "No use_case_name provided"}, 400)
                return
            # If error_logs not provided directly, gather from log files
            command = payload.get("command", "")
            device_info = None
            if not error_logs:
                context = get_failure_context(use_case)
                error_logs = context["error_logs"]
                command = command or context["command"]
                device_info = context["device_info"]
            else:
                try:
                    device_info = get_device_info()
                except Exception:
                    pass
            if not error_logs:
                self.send_json({"error": f"No error logs found for test case: {use_case}"}, 404)
                return
            # Call QGenie analysis
            result = analyze_failure_with_qgenie(use_case, error_logs, command=command, device_info=device_info)
            self.send_json(result)
        elif path == "/api/qgenie_status":
            # Return whether QGenie is configured
            self.send_json({
                "configured": bool(QGENIE_API_URL),
                "api_url": QGENIE_API_URL[:50] + "..." if len(QGENIE_API_URL) > 50 else QGENIE_API_URL,
                "model": QGENIE_MODEL or "(default)",
                "has_key": bool(QGENIE_API_KEY),
            })
        elif path == "/api/download_artifacts":
            # Start the artifact download — but ONLY if the device has internet.
            state = get_artifact_state()
            if state.get("running"):
                self.send_json({"status": "already_running",
                                "message": "Artifact download is already in progress."})
                return
            if not check_internet_connectivity():
                self.send_json({
                    "error": "The device is not connected to the internet. "
                             "Connect the device to the internet and try again.",
                    "no_internet": True,
                }, 503)
                return
            t = threading.Thread(target=run_artifact_download_background, daemon=True)
            t.start()
            self.send_json({"status": "started",
                            "message": "Artifact download started. Poll /api/artifact_progress for updates."})
        else:
            self.send_json({"error": "Not found"}, 404)


# ─── Embedded HTML UI ──────────────────────────────────────────────────────────
def get_index_html():
    return r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>SampleX — Qualcomm AI Automation</title>
<style>
:root{--bg:#0a0e14;--surface:#131920;--surface2:#1a2230;--border:#2a3444;--border-light:#3a4a5a;--accent:#0078d4;--accent2:#4fc3f7;--accent3:#00bcd4;--green:#4caf50;--green-light:#81c784;--red:#f44336;--red-light:#ef5350;--yellow:#ffc107;--orange:#ff9800;--text:#e0e6ed;--text-dim:#8899aa;--text-bright:#ffffff;--font:'Segoe UI','Roboto',-apple-system,sans-serif;--font-mono:'JetBrains Mono','Fira Code','Consolas',monospace;--radius:10px;--shadow:0 4px 20px rgba(0,0,0,.3)}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:var(--font);font-size:14px;line-height:1.5}
header{background:linear-gradient(135deg,#0d1520,#152030);border-bottom:1px solid var(--border);padding:14px 28px;display:flex;align-items:center;gap:18px;box-shadow:0 2px 10px rgba(0,0,0,.3)}
.header-logo{display:flex;align-items:center;gap:12px}
.header-logo svg{width:36px;height:36px}
.header-title{font-size:18px;font-weight:700;color:var(--text-bright);letter-spacing:.5px}
.header-subtitle{font-size:11px;color:var(--text-dim);margin-top:2px}
.header-right{margin-left:auto;display:flex;align-items:center;gap:16px}
.soc-badge{background:linear-gradient(135deg,rgba(0,120,212,.2),rgba(79,195,247,.1));border:1px solid var(--accent);border-radius:20px;padding:6px 16px;display:flex;align-items:center;gap:8px;font-size:12px;color:var(--accent2)}
.soc-badge .soc-label{color:var(--text-dim);font-size:10px;text-transform:uppercase}
.soc-badge .soc-value{font-weight:700;color:var(--accent2)}
.status-indicator{display:flex;align-items:center;gap:6px;font-size:11px;color:var(--green)}
.status-dot{width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 8px var(--green);animation:pulse 2s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.4}}
.app-bar{background:var(--surface);border-bottom:1px solid var(--border);padding:12px 28px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.app-bar-section{display:flex;align-items:center;gap:10px}
.app-bar-label{font-size:11px;color:var(--text-dim);text-transform:uppercase;letter-spacing:1px;white-space:nowrap}
.app-select{background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:8px 12px;font-family:var(--font-mono);font-size:12px;outline:none;cursor:pointer;min-width:300px;transition:border-color .2s}
.app-select:focus{border-color:var(--accent2)}
.app-select option{background:var(--bg);color:var(--text)}
.container{display:grid;grid-template-columns:300px 1fr;height:calc(100vh - 115px)}
.sidebar{background:var(--surface);border-right:1px solid var(--border);overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:14px}
.sidebar-section{margin-bottom:4px}
.sidebar-title{font-size:10px;text-transform:uppercase;letter-spacing:1.2px;color:var(--text-dim);margin-bottom:10px;font-weight:600;display:flex;align-items:center;gap:6px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);overflow:hidden;box-shadow:var(--shadow)}
.card-header{padding:10px 16px;background:var(--surface2);border-bottom:1px solid var(--border);font-size:11px;text-transform:uppercase;letter-spacing:1px;color:var(--accent2);display:flex;align-items:center;gap:8px;font-weight:600}
.card-body{padding:14px}
.info-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.info-item{background:rgba(255,255,255,.02);border-radius:6px;padding:8px 10px;border:1px solid rgba(255,255,255,.04)}
.info-label{font-size:9px;color:var(--text-dim);text-transform:uppercase;margin-bottom:2px;letter-spacing:.5px}
.info-value{font-size:12px;color:var(--text);word-break:break-all;font-family:var(--font-mono)}
.main{overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:14px}
.tab-bar{display:flex;gap:2px;background:var(--surface);border-radius:8px;padding:3px;border:1px solid var(--border)}
.tab{padding:8px 16px;border-radius:6px;cursor:pointer;font-size:12px;border:none;background:transparent;color:var(--text-dim);transition:all .2s;font-weight:500;font-family:var(--font)}
.tab.active{background:var(--accent);color:#fff;box-shadow:0 2px 8px rgba(0,120,212,.3)}
.tab:hover:not(.active){color:var(--accent2);background:rgba(79,195,247,.05)}
.tab-content{display:none}
.tab-content.active{display:block}
textarea,input[type=text]{width:100%;background:var(--bg);border:1px solid var(--border);border-radius:6px;color:var(--text);font-family:var(--font-mono);font-size:13px;padding:10px;resize:vertical;outline:none;transition:border-color .2s}
textarea:focus,input[type=text]:focus{border-color:var(--accent2);box-shadow:0 0 0 2px rgba(79,195,247,.1)}
.cmd-row{display:flex;gap:8px;margin-bottom:10px}
.cmd-row input{flex:1}
button{padding:8px 18px;border-radius:6px;border:none;cursor:pointer;font-family:var(--font);font-size:12px;font-weight:600;transition:all .2s;white-space:nowrap}
.btn-primary{background:var(--accent);color:#fff}
.btn-primary:hover{background:#1a8fe8;box-shadow:0 2px 8px rgba(0,120,212,.3)}
.btn-success{background:var(--green);color:#fff}
.btn-success:hover{background:#66bb6a}
.btn-danger{background:var(--red);color:#fff}
.btn-danger:hover{background:#e53935}
.btn-warning{background:var(--orange);color:#fff}
.btn-warning:hover{background:#ffa726}
.btn-outline{background:transparent;border:1px solid var(--border);color:var(--text-dim)}
.btn-outline:hover{border-color:var(--accent2);color:var(--accent2)}
.btn-sm{padding:5px 12px;font-size:11px}
.btn-lg{padding:10px 24px;font-size:14px}
button:disabled{opacity:.5;cursor:not-allowed}
.output-box{background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:14px;min-height:150px;max-height:450px;overflow-y:auto;white-space:pre-wrap;word-break:break-all;font-size:12px;line-height:1.7;font-family:var(--font-mono)}
.output-box .stdout{color:var(--green-light)}
.output-box .stderr{color:var(--red-light)}
.output-box .info{color:var(--accent2)}
.output-box .warn{color:var(--yellow)}
.results-summary{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}
.stat-card{background:var(--surface2);border-radius:8px;padding:14px;text-align:center;border:1px solid var(--border)}
.stat-value{font-size:28px;font-weight:700;margin-bottom:4px}
.stat-label{font-size:10px;text-transform:uppercase;color:var(--text-dim);letter-spacing:1px}
.stat-value.pass{color:var(--green)}
.stat-value.fail{color:var(--red)}
.stat-value.total{color:var(--accent2)}
.stat-value.rate{color:var(--yellow)}
.results-table{width:100%;border-collapse:collapse;font-size:12px}
.results-table th{background:var(--surface2);padding:10px 12px;text-align:left;border-bottom:1px solid var(--border);color:var(--text-dim);font-size:10px;text-transform:uppercase;letter-spacing:.5px}
.results-table td{padding:8px 12px;border-bottom:1px solid rgba(255,255,255,.04);font-family:var(--font-mono);font-size:11px}
.results-table tr:hover{background:rgba(79,195,247,.03)}
.status-badge{padding:3px 10px;border-radius:12px;font-size:10px;font-weight:600;text-transform:uppercase}
.status-working{background:rgba(76,175,80,.15);color:var(--green);border:1px solid rgba(76,175,80,.3)}
.status-not-working{background:rgba(244,67,54,.15);color:var(--red);border:1px solid rgba(244,67,54,.3)}
.log-controls{display:flex;gap:8px;margin-bottom:12px;align-items:center;flex-wrap:wrap}
.log-filter{padding:5px 12px;border-radius:4px;border:1px solid var(--border);background:transparent;color:var(--text-dim);font-size:11px;cursor:pointer;font-family:var(--font);transition:all .15s}
.log-filter.active{border-color:var(--accent);color:var(--accent2);background:rgba(0,120,212,.1)}
.log-filter:hover:not(.active){border-color:var(--accent2);color:var(--text)}
.log-filter.error{border-color:var(--red);color:var(--red)}
.log-filter.error.active{background:rgba(244,67,54,.1)}
.log-filter.warning{border-color:var(--yellow);color:var(--yellow)}
.log-filter.warning.active{background:rgba(255,193,7,.1)}
.log-entry{padding:4px 8px;border-radius:3px;margin-bottom:2px;font-size:11px;font-family:var(--font-mono);line-height:1.6}
.log-entry.error{background:rgba(244,67,54,.05);border-left:3px solid var(--red)}
.log-entry.warning{background:rgba(255,193,7,.05);border-left:3px solid var(--yellow)}
.log-entry.info{border-left:3px solid var(--accent)}
.log-entry.debug{border-left:3px solid var(--border);color:var(--text-dim)}
.log-entry .log-level{display:inline-block;min-width:55px;font-weight:600;font-size:10px}
.log-entry .log-app{color:var(--accent2);margin-right:8px;font-size:10px}
.log-entry .log-msg{color:var(--text)}
.log-box{background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:12px;height:400px;overflow-y:auto;white-space:pre-wrap;word-break:break-all;font-size:11px;line-height:1.7;color:var(--text-dim);font-family:var(--font-mono)}
.quick-cmds{display:flex;flex-wrap:wrap;gap:5px}
.quick-cmd{padding:4px 10px;border-radius:4px;border:1px solid var(--border);background:transparent;color:var(--text-dim);font-size:10px;cursor:pointer;font-family:var(--font-mono);transition:all .15s}
.quick-cmd:hover{border-color:var(--accent2);color:var(--accent2);background:rgba(79,195,247,.05)}
.script-item{display:flex;align-items:center;gap:8px;padding:7px 10px;background:rgba(255,255,255,.02);border-radius:6px;border:1px solid rgba(255,255,255,.04);margin-bottom:5px}
.script-name{flex:1;font-size:12px;font-family:var(--font-mono)}
.badge{font-size:9px;padding:2px 6px;border-radius:8px;background:rgba(0,120,212,.15);color:var(--accent2);border:1px solid rgba(0,120,212,.3)}
.spinner{display:inline-block;width:14px;height:14px;border:2px solid var(--border);border-top-color:var(--accent2);border-radius:50%;animation:spin .7s linear infinite;vertical-align:middle}
@keyframes spin{to{transform:rotate(360deg)}}
.rc-ok{color:var(--green);font-weight:600}
.rc-err{color:var(--red);font-weight:600}
.progress-bar-container{background:var(--bg);border-radius:8px;height:24px;overflow:hidden;border:1px solid var(--border);margin:10px 0}
.progress-bar{height:100%;background:linear-gradient(90deg,var(--accent),var(--accent2));border-radius:8px;transition:width .5s ease;display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:600;color:#fff;min-width:0}
.soc-panel{background:linear-gradient(135deg,rgba(0,120,212,.08),rgba(79,195,247,.04));border:1px solid rgba(0,120,212,.3);border-radius:8px;padding:12px}
.soc-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.soc-item{display:flex;flex-direction:column;gap:2px}
.soc-item-label{font-size:9px;color:var(--text-dim);text-transform:uppercase}
.soc-item-value{font-size:12px;color:var(--accent2);font-family:var(--font-mono);font-weight:600}
/* ─── Execution Progress Panel ─── */
.exec-progress-panel{background:linear-gradient(135deg,rgba(0,120,212,.06),rgba(79,195,247,.03));border:1px solid var(--accent);border-radius:10px;padding:16px;margin-bottom:14px;display:none;animation:fadeIn .3s ease}
.exec-progress-panel.visible{display:block}
@keyframes fadeIn{from{opacity:0;transform:translateY(-5px)}to{opacity:1;transform:translateY(0)}}
.exec-progress-header{display:flex;align-items:center;justify-content:space-between;margin-bottom:12px}
.exec-progress-title{font-size:13px;font-weight:700;color:var(--accent2);display:flex;align-items:center;gap:8px}
.exec-progress-stats{display:flex;gap:16px;font-size:11px}
.exec-stat{display:flex;flex-direction:column;align-items:center;gap:2px}
.exec-stat-value{font-weight:700;font-size:14px;color:var(--text-bright)}
.exec-stat-label{font-size:9px;color:var(--text-dim);text-transform:uppercase}
.exec-progress-bar-wrap{background:var(--bg);border-radius:12px;height:28px;overflow:hidden;border:1px solid var(--border);position:relative;margin-bottom:10px}
.exec-progress-bar-fill{height:100%;background:linear-gradient(90deg,#0078d4,#4fc3f7,#00bcd4);border-radius:12px;transition:width .4s ease;position:relative;overflow:hidden}
.exec-progress-bar-fill::after{content:'';position:absolute;top:0;left:0;right:0;bottom:0;background:linear-gradient(90deg,transparent,rgba(255,255,255,.15),transparent);animation:shimmer 2s infinite}
@keyframes shimmer{0%{transform:translateX(-100%)}100%{transform:translateX(100%)}}
.exec-progress-bar-text{position:absolute;top:0;left:0;right:0;bottom:0;display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:700;color:var(--text-bright);text-shadow:0 1px 3px rgba(0,0,0,.5)}
.exec-progress-message{font-size:12px;color:var(--text);font-family:var(--font-mono);padding:8px 12px;background:var(--bg);border-radius:6px;border:1px solid var(--border);display:flex;align-items:center;gap:8px}
.exec-progress-message .spinner{width:12px;height:12px}
.exec-progress-results{margin-top:10px;max-height:200px;overflow-y:auto;font-size:11px;font-family:var(--font-mono)}
.exec-result-item{display:flex;align-items:center;gap:8px;padding:3px 8px;border-radius:4px;margin-bottom:2px}
.exec-result-item.pass{color:var(--green)}
.exec-result-item.fail{color:var(--red)}
.exec-result-item .exec-result-icon{font-size:12px}
.exec-result-item .exec-result-idx{color:var(--text-dim);min-width:35px}
.exec-result-item .exec-result-name{flex:1}
/* ─── Log Hierarchy Styles ─── */
.log-hierarchy{overflow-y:auto;height:500px;background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:8px}
.log-app-group{margin-bottom:6px;border:1px solid var(--border);border-radius:6px;overflow:hidden}
.log-app-header{display:flex;align-items:center;gap:8px;padding:10px 14px;background:var(--surface2);cursor:pointer;user-select:none;font-size:12px;font-weight:600;color:var(--accent2);transition:background .15s}
.log-app-header:hover{background:rgba(79,195,247,.08)}
.log-app-header .toggle-icon{font-size:10px;transition:transform .2s;width:14px;text-align:center;color:var(--text-dim)}
.log-app-header .toggle-icon.open{transform:rotate(90deg)}
.log-app-header .app-name{flex:1}
.log-app-header .app-count{font-size:10px;color:var(--text-dim);font-weight:400}
.log-app-body{display:none;padding:4px 8px 8px 8px}
.log-app-body.open{display:block}
.log-tc-group{margin:4px 0;border:1px solid rgba(255,255,255,.04);border-radius:4px;overflow:hidden}
.log-tc-header{display:flex;align-items:center;gap:8px;padding:7px 12px;background:rgba(255,255,255,.02);cursor:pointer;user-select:none;font-size:11px;color:var(--text);transition:background .15s}
.log-tc-header:hover{background:rgba(79,195,247,.04)}
.log-tc-header .toggle-icon{font-size:9px;transition:transform .2s;width:12px;text-align:center;color:var(--text-dim)}
.log-tc-header .toggle-icon.open{transform:rotate(90deg)}
.log-tc-header .tc-name{flex:1;font-family:var(--font-mono);font-size:11px}
.log-tc-header .tc-count{font-size:9px;color:var(--text-dim)}
.log-tc-header .tc-errors{font-size:9px;color:var(--red);margin-left:6px}
.log-tc-header .tc-warnings{font-size:9px;color:var(--yellow);margin-left:4px}
.log-tc-body{display:none;padding:4px 8px;max-height:300px;overflow-y:auto}
.log-tc-body.open{display:block}
::-webkit-scrollbar{width:6px;height:6px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:var(--border);border-radius:3px}
::-webkit-scrollbar-thumb:hover{background:var(--border-light)}
</style>
</head>
<body>
<header>
  <div class="header-logo">
    <svg viewBox="0 0 36 36" fill="none"><rect width="36" height="36" rx="8" fill="#0078d4" fill-opacity="0.2"/><path d="M8 18L14 12L20 18L14 24Z" fill="#4fc3f7"/><path d="M16 18L22 12L28 18L22 24Z" fill="#0078d4"/><circle cx="18" cy="28" r="2" fill="#4fc3f7"/><circle cx="18" cy="8" r="2" fill="#0078d4"/></svg>
    <div>
      <div class="header-title">SampleX</div>
      <div class="header-subtitle">Qualcomm AI Sample Apps Automation &mdash; Target Device Dashboard</div>
    </div>
  </div>
  <div class="header-right">
    <div class="soc-badge" id="soc-badge">
      <div><div class="soc-label">Hostname</div><div class="soc-value" id="soc-id-display">Detecting...</div></div>
    </div>
    <div class="status-indicator"><div class="status-dot"></div><span>Online</span></div>
  </div>
</header>
<div class="app-bar">
  <div class="app-bar-section">
    <span class="app-bar-label">&#129302; AI Apps</span>
    <select id="app-select" class="app-select" style="min-width:240px"><option value="">-- AI Sample App --</option></select>
  </div>
  <div class="app-bar-section">
    <span class="app-bar-label">&#127909; MM Apps</span>
    <select id="mm-app-select" class="app-select" style="min-width:240px"><option value="">-- MM Sample App --</option><option disabled style="color:var(--text-dim)">(No MM modules added yet)</option></select>
  </div>
  <div class="app-bar-section">
    <button class="btn-primary" onclick="submitAppSelection()" id="run-app-btn">&#9654; Run Selected</button>
    <button class="btn-success" onclick="runAllApps()" id="run-all-btn">&#9654;&#9654; Run All AI (17)</button>
    <button class="btn-danger btn-sm" onclick="stopExecution()" id="stop-btn" style="display:none">&#9632; Stop</button>
    <button class="btn-outline btn-sm" onclick="loadStatus()" title="Refresh Results">&#8635; Results</button>
    <button class="btn-warning btn-sm" onclick="showExportMenu()" title="Export Executive Report">&#128196; Export Report &#9660;</button>
  </div>
</div>
<div class="container">
  <div class="sidebar">
    <div class="sidebar-section">
      <div class="sidebar-title">&#128268; SOC Information</div>
      <div class="soc-panel" id="soc-panel"><div class="soc-grid" id="soc-info-grid"><div class="soc-item"><div class="soc-item-label">Loading...</div></div></div></div>
    </div>
    <div class="sidebar-section">
      <div class="sidebar-title">&#128187; Device Information</div>
      <div class="card"><div class="card-body" style="padding:10px"><div class="info-grid" id="device-info"><div class="info-item"><div class="info-label">Loading...</div></div></div></div></div>
    </div>
    <div class="sidebar-section">
      <div class="sidebar-title">&#9889; Quick Commands</div>
      <div class="quick-cmds">
        <button class="quick-cmd" onclick="quickRun('uname -a')">uname -a</button>
        <button class="quick-cmd" onclick="quickRun('uptime')">uptime</button>
        <button class="quick-cmd" onclick="quickRun('free -h')">free -h</button>
        <button class="quick-cmd" onclick="quickRun('df -h')">df -h</button>
        <button class="quick-cmd" onclick="quickRun('ps aux | head -20')">ps aux</button>
        <button class="quick-cmd" onclick="quickRun('ip addr show')">ip addr</button>
        <button class="quick-cmd" onclick="quickRun('cat /etc/os-release')">OS info</button>
        <button class="quick-cmd" onclick="quickRun('dmesg | tail -30')">dmesg</button>
        <button class="quick-cmd" onclick="quickRun('ls /dev/video* 2>/dev/null || echo No video devices')">Video Devs</button>
        <button class="quick-cmd" onclick="quickRun('cat /sys/devices/soc0/soc_id 2>/dev/null || echo N/A')">SOC ID</button>
      </div>
    </div>
    <div class="sidebar-section">
      <div class="sidebar-title">&#128196; Scripts</div>
      <div id="script-list"><div style="color:var(--text-dim);font-size:11px;">Loading...</div></div>
    </div>
  </div>
  <div class="main">
    <div class="tab-bar">
      <button class="tab active" onclick="showTab('terminal')" id="tab-terminal">&#9654; Terminal</button>
      <button class="tab" onclick="showTab('results')" id="tab-results">&#128202; Results</button>
      <button class="tab" onclick="showTab('logs')" id="tab-logs">&#128269; Log Parser</button>
    </div>

    <!-- Terminal Tab -->
    <div class="tab-content active" id="panel-terminal">
      <!-- Execution Progress Panel -->
      <div class="exec-progress-panel" id="exec-progress-panel">
        <div class="exec-progress-header">
          <div class="exec-progress-title"><span class="spinner"></span> <span id="exec-title">Executing Tests...</span></div>
          <div class="exec-progress-stats">
            <div class="exec-stat"><div class="exec-stat-value" id="exec-stat-total">0</div><div class="exec-stat-label">Total</div></div>
            <div class="exec-stat"><div class="exec-stat-value" id="exec-stat-executed">0</div><div class="exec-stat-label">Executed</div></div>
            <div class="exec-stat"><div class="exec-stat-value" id="exec-stat-pending">0</div><div class="exec-stat-label">Pending</div></div>
          </div>
        </div>
        <div class="exec-progress-bar-wrap">
          <div class="exec-progress-bar-fill" id="exec-bar-fill" style="width:0%"></div>
          <div class="exec-progress-bar-text" id="exec-bar-text">0%</div>
        </div>
        <div class="exec-progress-message" id="exec-message">
          <span class="spinner"></span> <span id="exec-message-text">Initializing...</span>
        </div>
        <div class="exec-progress-results" id="exec-results-list"></div>
      </div>

      <div class="card">
        <div class="card-header">&#9654; Command Execution</div>
        <div class="card-body">
          <div class="cmd-row">
            <input type="text" id="cmd-input" placeholder="Enter shell command..." onkeydown="if(event.key==='Enter')runCommand()"/>
            <button class="btn-primary" onclick="runCommand()" id="run-btn">Run</button>
            <button class="btn-outline btn-sm" onclick="clearOutput()">Clear</button>
          </div>
          <div style="margin-bottom:8px;font-size:11px;color:var(--text-dim)">Timeout: <input type="text" id="timeout-input" value="60" style="width:50px;display:inline;padding:3px 6px;font-size:11px"/> seconds</div>
          <div class="output-box" id="output-box"><span class="info">Ready. Enter a command or select an AI application above.</span></div>
        </div>
      </div>
    </div>

    <!-- Results Tab -->
    <div class="tab-content" id="panel-results">
      <div class="card">
        <div class="card-header">&#128202; Test Results &mdash; Status Dashboard <button class="btn-sm btn-primary" style="margin-left:auto" onclick="loadStatus()">&#8635; Refresh</button></div>
        <div class="card-body">
          <div class="results-summary">
            <div class="stat-card"><div class="stat-value total" id="stat-total">0</div><div class="stat-label">Total Tests</div></div>
            <div class="stat-card"><div class="stat-value pass" id="stat-pass">0</div><div class="stat-label">Working</div></div>
            <div class="stat-card"><div class="stat-value fail" id="stat-fail">0</div><div class="stat-label">Not Working</div></div>
            <div class="stat-card"><div class="stat-value rate" id="stat-rate">0%</div><div class="stat-label">Pass Rate</div></div>
          </div>
          <div class="progress-bar-container"><div class="progress-bar" id="pass-progress" style="width:0%">0%</div></div>
          <div style="overflow-x:auto;margin-top:12px;">
            <table class="results-table"><thead><tr><th>#</th><th>Use Case</th><th>Status</th></tr></thead>
            <tbody id="results-tbody"><tr><td colspan="3" style="text-align:center;color:var(--text-dim)">No results yet. Run an application to see results.</td></tr></tbody></table>
          </div>
        </div>
      </div>
    </div>

    <!-- Log Parser Tab -->
    <div class="tab-content" id="panel-logs">
      <div class="card">
        <div class="card-header">&#128269; Application Log Parser <button class="btn-sm btn-primary" style="margin-left:auto" onclick="loadAppLogs()">&#8635; Refresh</button></div>
        <div class="card-body">
          <div class="log-controls">
            <select id="log-app-filter" class="app-select" style="min-width:200px;font-size:11px;padding:6px" onchange="loadAppLogs()"><option value="">All Applications</option></select>
            <button class="log-filter active" onclick="setLogFilter('ALL',this)" data-filter="ALL">All</button>
            <button class="log-filter error" onclick="setLogFilter('ERROR',this)" data-filter="ERROR">ERROR</button>
            <button class="log-filter warning" onclick="setLogFilter('WARN',this)" data-filter="WARN">WARN</button>
            <button class="log-filter" onclick="setLogFilter('INFO',this)" data-filter="INFO" style="border-color:var(--accent);color:var(--accent2)">INFO</button>
            <span style="margin-left:auto;font-size:11px;color:var(--text-dim)" id="log-count">0 entries</span>
          </div>
          <div class="log-hierarchy" id="app-log-box"><div style="color:var(--text-dim);text-align:center;padding:40px;">Select an application and click Refresh to load logs.</div></div>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
let currentLogFilter = 'ALL';
let progressPollTimer = null;

function showTab(name) {
  document.querySelectorAll('.tab-content').forEach(el => el.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(el => el.classList.remove('active'));
  document.getElementById('panel-' + name).classList.add('active');
  document.getElementById('tab-' + name).classList.add('active');
  if (name === 'results') loadStatus();
  if (name === 'logs') loadAppLogs();
}

// ─── Device & SOC Info ───────────────────────────────────────────────────
async function loadDeviceInfo() {
  try {
    const r = await fetch('/api/info');
    const d = await r.json();
    const socDisplay = document.getElementById('soc-id-display');
    socDisplay.textContent = d.hostname || 'Not Detected';
    const socGrid = document.getElementById('soc-info-grid');
    const socFields = [
      ['SOC ID', d.soc_id], ['SOC Name', d.soc_name],
      ['Machine', d.soc_machine], ['Family', d.soc_family],
      ['Revision', d.soc_revision], ['Serial', d.soc_serial],
    ];
    socGrid.innerHTML = socFields.map(([k,v]) =>
      '<div class="soc-item"><div class="soc-item-label">'+k+'</div><div class="soc-item-value">'+(v||'N/A')+'</div></div>'
    ).join('');
    const grid = document.getElementById('device-info');
    const fields = [
      ['Hostname', d.hostname], ['IP Address', d.ip_address],
      ['CPU', d.cpu], ['Memory', (d.memory_available||'?')+' / '+(d.memory_total||'?')],
      ['Disk Free', d.disk_available], ['Disk Total', d.disk_total],
      ['Time', d.timestamp],
    ];
    grid.innerHTML = fields.map(([k,v]) =>
      '<div class="info-item"><div class="info-label">'+k+'</div><div class="info-value">'+(v||'N/A')+'</div></div>'
    ).join('');
  } catch(e) {
    document.getElementById('device-info').innerHTML = '<div class="info-item"><div class="info-value" style="color:var(--red)">Failed to load</div></div>';
  }
}

// ─── Command Runner ──────────────────────────────────────────────────────
async function runCommand() {
  const cmd = document.getElementById('cmd-input').value.trim();
  if (!cmd) return;
  const timeout = parseInt(document.getElementById('timeout-input').value) || 60;
  const box = document.getElementById('output-box');
  const btn = document.getElementById('run-btn');
  box.innerHTML = '<span class="info">$ '+escHtml(cmd)+'\\n</span><span class="info"><span class="spinner"></span> Running...</span>';
  btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>';
  try {
    const r = await fetch('/api/run', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:cmd,timeout})});
    const d = await r.json();
    let html = '<span class="info">$ '+escHtml(cmd)+'\\n</span>';
    if (d.stdout) html += '<span class="stdout">'+escHtml(d.stdout)+'</span>';
    if (d.stderr) html += '<span class="stderr">'+escHtml(d.stderr)+'</span>';
    html += '\\n<span class="'+(d.returncode===0?'rc-ok':'rc-err')+'">[Exit code: '+d.returncode+']</span>';
    box.innerHTML = html;
  } catch(e) { box.innerHTML = '<span class="stderr">Error: '+escHtml(String(e))+'</span>'; }
  btn.disabled = false; btn.innerHTML = 'Run'; box.scrollTop = box.scrollHeight;
}

function quickRun(cmd) { document.getElementById('cmd-input').value = cmd; showTab('terminal'); runCommand(); }
function clearOutput() { document.getElementById('output-box').innerHTML = '<span class="info">Output cleared.</span>'; }

// ─── App Runner with Progress ────────────────────────────────────────────
async function loadAppList() {
  try {
    const r = await fetch('/api/apps');
    const apps = await r.json();
    const select = document.getElementById('app-select');
    const logFilter = document.getElementById('log-app-filter');
    select.innerHTML = '<option value="">-- Choose AI Application --</option>';
    apps.forEach(name => {
      select.innerHTML += '<option value="'+name+'">'+name+'</option>';
      logFilter.innerHTML += '<option value="'+name+'">'+name+'</option>';
    });
    select.innerHTML += '<option value="test-all-ai-application" style="color:#4caf50;font-weight:bold">&#9654;&#9654; Run All 17 Applications</option>';
  } catch(e) {}
}

function submitAppSelection() {
  const aiApp = document.getElementById('app-select').value;
  const mmApp = document.getElementById('mm-app-select').value;
  if (aiApp) {
    if (aiApp === 'test-all-ai-application') { runAllApps(); }
    else { runAppModule(aiApp); }
  } else if (mmApp) {
    alert('MM Sample Apps are not yet available. Modules will be added in a future update.');
  } else {
    alert('Please select an application from the AI or MM dropdown.');
  }
}

async function runAppModule(appName) {
  showTab('terminal');
  const box = document.getElementById('output-box');
  const btn = document.getElementById('run-app-btn');
  btn.disabled = true;
  // Show the app name in test case format (e.g. gst-ai-classification -> classification test cases)
  var tcDisplay = appName.replace(/-/g,'_');
  box.innerHTML = '<span class="info"><span class="spinner"></span> Executing: '+escHtml(tcDisplay)+'\\nWaiting for test case progress...</span>';
  try {
    const r = await fetch('/api/run_app', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({app_name:appName})});
    const d = await r.json();
    if (d.error) {
      box.innerHTML = '<span class="stderr">Error: '+escHtml(d.error)+'</span>';
      btn.disabled = false;
      return;
    }
    showProgressPanel(appName, 1);
    startProgressPolling();
  } catch(e) {
    box.innerHTML = '<span class="stderr">Error: '+escHtml(String(e))+'</span>';
    btn.disabled = false;
  }
}

async function runAllApps() {
  showTab('terminal');
  const box = document.getElementById('output-box');
  const btn = document.getElementById('run-all-btn');
  btn.disabled = true;
  document.getElementById('run-app-btn').disabled = true;
  box.innerHTML = '<span class="info"><span class="spinner"></span> Starting all 17 AI applications...</span>';
  try {
    const r = await fetch('/api/run_all_apps', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({})});
    const d = await r.json();
    if (d.error) {
      box.innerHTML = '<span class="stderr">Error: '+escHtml(d.error)+'</span>';
      btn.disabled = false;
      document.getElementById('run-app-btn').disabled = false;
      return;
    }
    showProgressPanel('All 17 AI Applications', 17);
    startProgressPolling();
  } catch(e) {
    box.innerHTML = '<span class="stderr">Error: '+escHtml(String(e))+'</span>';
    btn.disabled = false;
    document.getElementById('run-app-btn').disabled = false;
  }
}

// ─── Progress Polling ────────────────────────────────────────────────────
function showProgressPanel(title, total) {
  const panel = document.getElementById('exec-progress-panel');
  panel.classList.add('visible');
  document.getElementById('exec-title').textContent = 'Executing: ' + title;
  var titleEl = document.querySelector('.exec-progress-title');
  var spinnerEl = titleEl.querySelector('.spinner');
  if (spinnerEl) spinnerEl.style.display = 'inline-block';
  document.getElementById('exec-stat-total').textContent = String(total);
  document.getElementById('exec-stat-executed').textContent = '0';
  document.getElementById('exec-stat-pending').textContent = String(total);
  document.getElementById('exec-bar-fill').style.width = '0%';
  document.getElementById('exec-bar-text').textContent = '0%';
  document.getElementById('exec-message-text').textContent = 'Initializing...';
  document.getElementById('exec-results-list').innerHTML = '';
}

function startProgressPolling() {
  if (progressPollTimer) clearInterval(progressPollTimer);
  progressPollTimer = setInterval(pollProgress, 1000);
  pollProgress();
  document.getElementById('stop-btn').style.display='';
}

function stopProgressPolling() {
  if (progressPollTimer) {
    clearInterval(progressPollTimer);
    progressPollTimer = null;
  }
}

async function pollProgress() {
  try {
    const r = await fetch('/api/progress');
    const p = await r.json();
    updateProgressUI(p);
    if (p.phase === 'completed' || p.phase === 'error') {
      stopProgressPolling();
      onExecutionComplete(p);
    }
  } catch(e) {}
}

function updateProgressUI(p) {
  const totalApps = p.total_apps || 0;
  const executed = p.current_index || 0;
  const pending = Math.max(0, totalApps - executed);
  document.getElementById('exec-stat-total').textContent = String(totalApps);
  document.getElementById('exec-stat-executed').textContent = String(executed);
  document.getElementById('exec-stat-pending').textContent = String(pending);

  const pct = p.percent || 0;
  document.getElementById('exec-bar-fill').style.width = pct + '%';
  document.getElementById('exec-bar-text').textContent = pct + '%';

  if (p.phase === 'running') {
    document.getElementById('exec-message').innerHTML = '<span class="spinner" style="width:12px;height:12px"></span> <span id="exec-message-text">' + escHtml(p.message) + '</span>';
    var titleEl = document.querySelector('.exec-progress-title');
    var spinnerEl = titleEl.querySelector('.spinner');
    if (spinnerEl) spinnerEl.style.display = 'inline-block';
  } else if (p.phase === 'completed') {
    document.getElementById('exec-message').innerHTML = '<span style="color:var(--green)">&#10004;</span> <span id="exec-message-text" style="color:var(--green)">' + escHtml(p.message) + '</span>';
    document.getElementById('exec-bar-fill').style.width = '100%';
    document.getElementById('exec-bar-text').textContent = '100% Complete';
    var titleEl = document.querySelector('.exec-progress-title');
    var spinnerEl = titleEl.querySelector('.spinner');
    if (spinnerEl) spinnerEl.style.display = 'none';
    document.getElementById('exec-title').innerHTML = '&#10004; Execution Complete';
  }

  const listEl = document.getElementById('exec-results-list');
  let listHtml = '';
  if (p.results && p.results.length > 0) {
    listHtml += p.results.map(r => {
      const cls = r.status === 'PASS' ? 'pass' : 'fail';
      const icon = r.status === 'PASS' ? '&#10004;' : '&#10008;';
      const tcInfo = r.test_cases ? ' ('+r.test_cases+' tests)' : '';
      return '<div class="exec-result-item '+cls+'"><span class="exec-result-icon">'+icon+'</span><span class="exec-result-idx">['+r.index+'/'+p.total_apps+']</span><span class="exec-result-name">'+escHtml(r.app)+tcInfo+'</span></div>';
    }).join('');
  }
  if (p.tc_results && p.tc_results.length > 0 && p.phase === 'running') {
    listHtml += '<div style="margin-top:4px;padding-top:4px;border-top:1px solid var(--border);color:var(--text-dim);font-size:10px;margin-bottom:2px;">Test cases for '+escHtml(p.current_app)+' ('+p.tc_index+'/'+p.tc_total+'):</div>';
    listHtml += p.tc_results.map(tc => {
      const cls = tc.status === 'WORKING' ? 'pass' : 'fail';
      const icon = tc.status === 'WORKING' ? '&#10004;' : '&#10008;';
      let errHtml = '';
      if (tc.status !== 'WORKING' && tc.error) {
        const errId = 'tc-err-' + tc.index;
        errHtml = '<span class="err-toggle" onclick="event.stopPropagation();var el=document.getElementById(&#39;'+errId+'&#39;);el.style.display=el.style.display===&#39;none&#39;?&#39;block&#39;:&#39;none&#39;;" style="cursor:pointer;margin-left:6px;color:var(--yellow);font-size:10px;" title="Show error details">&#9660; Logs</span>'
          + '<div id="'+errId+'" style="display:none;margin-top:3px;margin-left:20px;padding:4px 8px;background:rgba(244,67,54,.08);border:1px solid rgba(244,67,54,.2);border-radius:4px;font-size:9px;color:var(--red-light);white-space:pre-wrap;word-break:break-all;max-height:80px;overflow-y:auto;">'+escHtml(tc.error)+'</div>';
      }
      return '<div class="exec-result-item '+cls+'" style="padding-left:16px;font-size:10px;flex-wrap:wrap;"><span class="exec-result-icon">'+icon+'</span><span class="exec-result-idx">'+tc.index+'/'+p.tc_total+'</span><span class="exec-result-name">'+escHtml(tc.name)+'</span>'+errHtml+'</div>';
    }).join('');
  }
  if (listHtml) {
    listEl.innerHTML = listHtml;
    listEl.scrollTop = listEl.scrollHeight;
  }
}

function onExecutionComplete(p) {
  const box = document.getElementById('output-box');
  let html = '<span class="info">&#9654; Execution Complete\\n</span>';
  if (p.output) html += '<span class="stdout">'+escHtml(p.output)+'</span>';
  if (p.stderr) html += '<span class="stderr">'+escHtml(p.stderr)+'</span>';
  html += '\\n<span class="'+(p.returncode===0?'rc-ok':'rc-err')+'">[Exit code: '+p.returncode+']</span>';
  box.innerHTML = html;
  box.scrollTop = box.scrollHeight;
  document.getElementById('run-app-btn').disabled = false;
  document.getElementById('run-all-btn').disabled = false;
  document.getElementById('stop-btn').style.display='none';
  document.getElementById('stop-btn').disabled=false;
  document.getElementById('stop-btn').innerHTML='&#9632; Stop';
  loadStatus();
}

// ─── Status / Results ────────────────────────────────────────────────────
async function loadStatus() {
  try {
    const r = await fetch('/api/status');
    const data = await r.json();
    const total = data.length;
    const pass = data.filter(d => d.status === 'WORKING').length;
    const fail = data.filter(d => d.status !== 'WORKING').length;
    const rate = total > 0 ? Math.round((pass/total)*100) : 0;
    document.getElementById('stat-total').textContent = total;
    document.getElementById('stat-pass').textContent = pass;
    document.getElementById('stat-fail').textContent = fail;
    document.getElementById('stat-rate').textContent = rate + '%';
    const prog = document.getElementById('pass-progress');
    prog.style.width = rate + '%';
    prog.textContent = rate + '% Pass';
    const tbody = document.getElementById('results-tbody');
    if (data.length === 0) {
      tbody.innerHTML = '<tr><td colspan="3" style="text-align:center;color:var(--text-dim)">No results yet. Run an application to see results.</td></tr>';
    } else {
      tbody.innerHTML = data.map((item, idx) => {
        const cls = item.status === 'WORKING' ? 'status-working' : 'status-not-working';
        let analyzeBtn = '';
        if (item.status !== 'WORKING') {
          analyzeBtn = ' <button onclick="analyzeWithQGenie(&#39;'+escHtml(item.use_case_name).replace(/'/g,'&#39;')+'&#39;)" style="padding:2px 8px;font-size:9px;border-radius:4px;border:1px solid var(--accent);background:rgba(0,120,212,.1);color:var(--accent2);cursor:pointer;font-weight:600;margin-left:6px;" title="Analyze with QGenie AI">&#129302; Analyze</button>';
        }
        let errRow = '';
        if (item.status !== 'WORKING' && item.error) {
          const eid = 'res-err-' + idx;
          errRow = '<tr><td colspan="3" style="padding:0 12px 8px 12px;">'
            + '<span onclick="var el=document.getElementById(&#39;'+eid+'&#39;);el.style.display=el.style.display===&#39;none&#39;?&#39;block&#39;:&#39;none&#39;;this.textContent=el.style.display===&#39;none&#39;?&#39;\\u25B6 Show Error Logs&#39;:&#39;\\u25BC Hide Error Logs&#39;;" style="cursor:pointer;color:var(--yellow);font-size:10px;font-weight:600;">&#9654; Show Error Logs</span>'
            + '<div id="'+eid+'" style="display:none;margin-top:4px;padding:6px 10px;background:rgba(244,67,54,.06);border:1px solid rgba(244,67,54,.2);border-radius:4px;font-size:10px;color:var(--red-light);font-family:var(--font-mono);white-space:pre-wrap;word-break:break-all;max-height:100px;overflow-y:auto;">'+escHtml(item.error)+'</div>'
            + '</td></tr>';
        }
        return '<tr><td>'+(idx+1)+'</td><td>'+escHtml(item.use_case_name)+'</td><td><span class="status-badge '+cls+'">'+escHtml(item.status)+'</span>'+analyzeBtn+'</td></tr>' + errRow;
      }).join('');
    }
  } catch(e) {}
}

// ─── Log Parser (Hierarchical) ───────────────────────────────────────────
// allAppLogs caches the full unfiltered log data so filter buttons work
// instantly without a server round-trip.
let allAppLogs = [];

function setLogFilter(filter, el) {
  currentLogFilter = filter;
  document.querySelectorAll('.log-filter').forEach(b => b.classList.remove('active'));
  if (el) el.classList.add('active');
  renderAppLogs();  // client-side only — no re-fetch
}

async function loadAppLogs() {
  const app = document.getElementById('log-app-filter').value;
  const box = document.getElementById('app-log-box');
  // Always fetch ALL lines; filtering is done client-side
  let url = '/api/app_logs';
  if (app) url += '?app='+encodeURIComponent(app);
  box.innerHTML = '<div style="color:var(--text-dim);text-align:center;padding:40px;"><span class="spinner"></span> Loading logs...</div>';
  try {
    const r = await fetch(url);
    allAppLogs = await r.json();
    renderAppLogs();
  } catch(e) { box.innerHTML = '<div style="color:var(--red)">Error loading logs: '+escHtml(String(e))+'</div>'; }
}

function renderAppLogs() {
  const box = document.getElementById('app-log-box');
  const total = allAppLogs.length;
  if (total === 0) {
    document.getElementById('log-count').textContent = '0 entries';
    box.innerHTML = '<div style="color:var(--text-dim);text-align:center;padding:40px;">No log entries found. Select an application and click Refresh.</div>';
    return;
  }
  // Apply client-side filter
  const filtered = currentLogFilter === 'ALL' ? allAppLogs
    : allAppLogs.filter(l => l.level === currentLogFilter);
  document.getElementById('log-count').textContent =
    filtered.length + (total !== filtered.length ? ' of '+total : '') + ' entries';
  if (filtered.length === 0) {
    box.innerHTML = '<div style="color:var(--text-dim);text-align:center;padding:40px;">No '
      +currentLogFilter.toLowerCase()+' entries found in '+total+' total log lines.</div>';
    return;
  }
  // Group filtered logs by app > test case (file)
  const grouped = {};
  filtered.forEach(l => {
    if (!grouped[l.app]) grouped[l.app] = {};
    if (!grouped[l.app][l.file]) grouped[l.app][l.file] = [];
    grouped[l.app][l.file].push(l);
  });
  // Render hierarchy
  const levelColors = {ERROR:'var(--red)',WARNING:'var(--yellow)',INFO:'var(--accent2)',DEBUG:'var(--text-dim)'};
  let html = '';
  const appNames = Object.keys(grouped).sort();
  appNames.forEach((appName, appIdx) => {
    const files = grouped[appName];
    const fileNames = Object.keys(files).sort();
    const totalAppLogs = fileNames.reduce((sum, f) => sum + files[f].length, 0);
    const appErrors = fileNames.reduce((sum, f) => sum + files[f].filter(l => l.level === 'ERROR').length, 0);
    html += '<div class="log-app-group">';
    html += '<div class="log-app-header" onclick="toggleLogApp(this)">';
    html += '<span class="toggle-icon">&#9654;</span>';
    html += '<span class="app-name">'+escHtml(appName)+'</span>';
    if (appErrors > 0) html += '<span style="color:var(--red);font-size:10px;font-weight:400;">'+appErrors+' errors</span>';
    html += '<span class="app-count">'+fileNames.length+' test cases &middot; '+totalAppLogs+' lines</span>';
    html += '</div>';
    html += '<div class="log-app-body">';
    fileNames.forEach((fileName, tcIdx) => {
      const entries = files[fileName];
      // Derive test case name from filename: strip app prefix and .log extension
      let tcName = fileName;
      if (tcName.endsWith('.log')) tcName = tcName.slice(0, -4);
      if (tcName.startsWith(appName + '_')) tcName = tcName.slice(appName.length + 1);
      const tcErrors = entries.filter(l => l.level === 'ERROR').length;
      const tcWarnings = entries.filter(l => l.level === 'WARNING').length;
      html += '<div class="log-tc-group">';
      html += '<div class="log-tc-header" onclick="toggleLogTc(this)">';
      html += '<span class="toggle-icon">&#9654;</span>';
      html += '<span class="tc-name">'+escHtml(tcName)+'</span>';
      if (tcErrors > 0) html += '<span class="tc-errors">&#9888; '+tcErrors+' errors</span>';
      if (tcWarnings > 0) html += '<span class="tc-warnings">&#9888; '+tcWarnings+' warnings</span>';
      html += '<span class="tc-count">'+entries.length+' lines</span>';
      html += '</div>';
      html += '<div class="log-tc-body">';
      entries.forEach(l => {
        const cls = l.level.toLowerCase();
        html += '<div class="log-entry '+cls+'"><span class="log-level" style="color:'+levelColors[l.level]+'">'+l.level+'</span><span class="log-msg">'+escHtml(l.message)+'</span></div>';
      });
      html += '</div></div>';
    });
    html += '</div></div>';
  });
  box.innerHTML = html;
}

function toggleLogApp(header) {
  const icon = header.querySelector('.toggle-icon');
  const body = header.nextElementSibling;
  const isOpen = body.classList.contains('open');
  if (isOpen) {
    body.classList.remove('open');
    icon.classList.remove('open');
  } else {
    body.classList.add('open');
    icon.classList.add('open');
  }
}

function toggleLogTc(header) {
  const icon = header.querySelector('.toggle-icon');
  const body = header.nextElementSibling;
  const isOpen = body.classList.contains('open');
  if (isOpen) {
    body.classList.remove('open');
    icon.classList.remove('open');
  } else {
    body.classList.add('open');
    icon.classList.add('open');
  }
}

// ─── Script Management (sidebar only) ───────────────────────────────────
async function loadScriptList() {
  try {
    const r = await fetch('/api/scripts');
    const scripts = await r.json();
    const list = document.getElementById('script-list');
    if (!scripts.length) { list.innerHTML = '<div style="color:var(--text-dim);font-size:11px;">No scripts found.</div>'; return; }
    list.innerHTML = scripts.map(s =>
      '<div class="script-item"><span class="script-name">'+escHtml(s.name)+'</span><button class="btn-primary btn-sm" style="padding:2px 8px;font-size:9px;" onclick="runScript(&#39;'+escHtml(s.name)+'&#39;)">Run</button></div>'
    ).join('');
  } catch(e) {}
}

function stopExecution() {
  var btn = document.getElementById('stop-btn');
  btn.disabled = true;
  btn.innerHTML = '&#9632; Stopping...';
  fetch('/api/stop_execution', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({})})
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (d.error) { btn.disabled = false; btn.innerHTML = '&#9632; Stop'; alert(d.error); }
    })
    .catch(function(e){ btn.disabled = false; btn.innerHTML = '&#9632; Stop'; });
}

async function runScript(scriptName) {
  showTab('terminal');
  const box = document.getElementById('output-box');
  box.innerHTML = '<span class="info"><span class="spinner"></span> Running script: '+escHtml(scriptName)+'...</span>';
  try {
    const r = await fetch('/api/run_script', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({script:scriptName})});
    const d = await r.json();
    let html = '<span class="info">$ bash scripts/'+escHtml(scriptName)+'\\n</span>';
    if (d.stdout) html += '<span class="stdout">'+escHtml(d.stdout)+'</span>';
    if (d.stderr) html += '<span class="stderr">'+escHtml(d.stderr)+'</span>';
    html += '\\n<span class="'+(d.returncode===0?'rc-ok':'rc-err')+'">[Exit code: '+d.returncode+']</span>';
    box.innerHTML = html;
  } catch(e) { box.innerHTML = '<span class="stderr">Error: '+escHtml(String(e))+'</span>'; }
  box.scrollTop = box.scrollHeight;
}

// ─── QGenie AI Analysis ──────────────────────────────────────────────────
async function analyzeWithQGenie(useCaseName) {
  const modal = document.getElementById('qgenie-modal');
  const body = document.getElementById('qgenie-body');
  modal.style.display = 'flex';
  body.innerHTML = '<div style="text-align:center;padding:40px;"><span class="spinner"></span><div style="margin-top:12px;color:var(--accent2);font-size:13px;">Analyzing failure with QGenie AI...</div><div style="margin-top:6px;color:var(--text-dim);font-size:11px;">This may take 10-30 seconds</div></div>';
  try {
    const r = await fetch('/api/analyze_failure', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({use_case_name:useCaseName})});
    const d = await r.json();
    if (d.error) {
      let html = '<div style="color:var(--red);font-weight:600;margin-bottom:10px;">&#9888; Analysis Error</div>';
      html += '<div style="background:rgba(244,67,54,.06);border:1px solid rgba(244,67,54,.2);border-radius:6px;padding:12px;font-size:12px;color:var(--red-light);white-space:pre-wrap;">'+escHtml(d.error)+'</div>';
      if (d.config_help) {
        html += '<div style="margin-top:12px;background:rgba(79,195,247,.06);border:1px solid rgba(79,195,247,.2);border-radius:6px;padding:12px;font-size:11px;color:var(--accent2);white-space:pre-wrap;font-family:var(--font-mono);">'+escHtml(d.config_help)+'</div>';
      }
      body.innerHTML = html;
    } else {
      let html = '<div style="display:flex;align-items:center;gap:8px;margin-bottom:12px;"><span style="font-size:16px;">&#129302;</span><span style="font-weight:700;color:var(--accent2);font-size:13px;">QGenie Analysis</span>';
      if (d.model) html += '<span style="font-size:9px;background:rgba(79,195,247,.1);border:1px solid rgba(79,195,247,.3);border-radius:8px;padding:2px 8px;color:var(--accent2);">'+escHtml(d.model)+'</span>';
      html += '</div>';
      html += '<div style="background:var(--bg);border:1px solid var(--border);border-radius:8px;padding:14px;font-size:12px;line-height:1.8;white-space:pre-wrap;word-break:break-word;max-height:400px;overflow-y:auto;font-family:var(--font-mono);">'+escHtml(d.analysis)+'</div>';
      if (d.tokens_used && d.tokens_used.total_tokens) {
        html += '<div style="margin-top:8px;font-size:9px;color:var(--text-dim);text-align:right;">Tokens used: '+d.tokens_used.total_tokens+'</div>';
      }
      body.innerHTML = html;
    }
  } catch(e) {
    body.innerHTML = '<div style="color:var(--red);">Failed to connect to server: '+escHtml(String(e))+'</div>';
  }
}

function closeQGenieModal() {
  document.getElementById('qgenie-modal').style.display = 'none';
}

// ─── Export Report with History ──────────────────────────────────────────
async function showExportMenu() {
  try {
    const r = await fetch('/api/results_history');
    const history = await r.json();
    let menuHtml = '<div id="export-menu-backdrop" style="position:fixed;top:0;left:0;right:0;bottom:0;z-index:9998;background:rgba(0,0,0,.3);" onclick="closeExportMenu()"></div>';
    menuHtml += '<div id="export-menu" style="position:fixed;top:100px;left:50%;transform:translateX(-50%);background:var(--surface);border:1px solid var(--accent);border-radius:10px;padding:16px;z-index:9999;min-width:380px;box-shadow:0 8px 40px rgba(0,0,0,.5);">';
    menuHtml += '<div style="font-weight:700;color:var(--accent2);margin-bottom:12px;font-size:13px;">&#128196; Export Report</div>';
    menuHtml += '<div style="margin-bottom:10px;"><div style="font-size:10px;color:var(--text-dim);text-transform:uppercase;margin-bottom:6px;">Latest Run (Current)</div>';
    menuHtml += '<div style="display:flex;gap:6px;"><a href="/api/export_report" target="_blank" class="btn-warning btn-sm" style="text-decoration:none;display:inline-block;text-align:center;" onclick="setTimeout(closeExportMenu,100);">HTML Report</a>';
    menuHtml += '<a href="/api/export_report?format=csv" target="_blank" class="btn-outline btn-sm" style="text-decoration:none;display:inline-block;text-align:center;" onclick="setTimeout(closeExportMenu,100);">CSV/Excel</a>';
    menuHtml += '<a href="/api/export_report?format=json" target="_blank" class="btn-outline btn-sm" style="text-decoration:none;display:inline-block;text-align:center;" onclick="setTimeout(closeExportMenu,100);">JSON</a></div></div>';
    if (history && history.length > 0) {
      menuHtml += '<div style="border-top:1px solid var(--border);padding-top:10px;margin-top:8px;"><div style="font-size:10px;color:var(--text-dim);text-transform:uppercase;margin-bottom:6px;">Previous Runs (Last 5)</div>';
      history.forEach(function(h) {
        menuHtml += '<div style="display:flex;align-items:center;gap:8px;padding:5px 0;border-bottom:1px solid rgba(255,255,255,.04);font-size:11px;">';
        menuHtml += '<span style="color:var(--text);font-family:var(--font-mono);min-width:140px;">'+escHtml(h.display_time)+'</span>';
        menuHtml += '<span style="color:var(--green);font-size:10px;">'+h.passed+'/'+h.total+' pass</span>';
        menuHtml += '<a href="/api/export_report?run='+h.timestamp+'" target="_blank" class="btn-outline btn-sm" style="margin-left:auto;padding:2px 8px;font-size:9px;text-decoration:none;display:inline-block;text-align:center;" onclick="setTimeout(closeExportMenu,100);">HTML</a>';
        menuHtml += '<a href="/api/export_report?format=csv&run='+h.timestamp+'" target="_blank" class="btn-outline btn-sm" style="padding:2px 8px;font-size:9px;text-decoration:none;display:inline-block;text-align:center;" onclick="setTimeout(closeExportMenu,100);">CSV</a>';
        menuHtml += '</div>';
      });
      menuHtml += '</div>';
    } else {
      menuHtml += '<div style="color:var(--text-dim);font-size:11px;margin-top:8px;">No previous runs saved yet. Results are saved after each test execution.</div>';
    }
    menuHtml += '<div style="text-align:right;margin-top:10px;"><button class="btn-outline btn-sm" onclick="closeExportMenu()">Close</button></div></div>';
    closeExportMenu();
    document.body.insertAdjacentHTML('beforeend', menuHtml);
  } catch(e) {
    window.open('/api/export_report','_blank');
  }
}
function closeExportMenu() {
  var el = document.getElementById('export-menu');
  if (el) el.remove();
  var bd = document.getElementById('export-menu-backdrop');
  if (bd) bd.remove();
}

// ─── Utilities ───────────────────────────────────────────────────────────
function escHtml(s) { return String(s).replace(/&/g,'&amp;').replace(/\x3c/g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }

// ─── First-Run Onboarding & Artifact Download ─────────────────────────────
let artifactPollTimer = null;

function maybeShowWelcome() {
  // Show the welcome/prerequisite modal only on the first visit (per browser).
  try {
    if (sessionStorage.getItem('samplex_onboarded') === 'yes') return;
  } catch (e) { /* localStorage may be unavailable; show anyway */ }
  document.getElementById('welcome-modal').style.display = 'flex';
  // Enable the OK button only when all three prerequisites are checked.
  document.querySelectorAll('.prereq-chk').forEach(function (cb) {
    cb.addEventListener('change', updateWelcomeOkState);
  });
  updateWelcomeOkState();
}

function updateWelcomeOkState() {
  var monitor = document.getElementById('prereq-monitor').checked;
  var internet = document.getElementById('prereq-internet').checked;
  document.getElementById('welcome-ok-btn').disabled = !(monitor && internet);
}

function welcomeProceed() {
  // Remember that the user has completed onboarding.
  try { sessionStorage.setItem('samplex_onboarded', 'yes'); } catch (e) {}
  document.getElementById('welcome-modal').style.display = 'none';
  // If artifacts not yet downloaded, offer to download them now.
  var artifactsReady = document.getElementById('prereq-artifacts').checked;
  if (!artifactsReady) {
    openArtifactsModal();
  }
}

function openArtifactsModal() {
  // Reset the modal to its initial (question) state.
  document.getElementById('artifacts-progress').style.display = 'none';
  document.getElementById('artifacts-output').textContent = '';
  document.getElementById('artifacts-error').style.display = 'none';
  document.getElementById('artifacts-actions').style.display = 'flex';
  document.getElementById('artifacts-yes-btn').disabled = false;
  document.getElementById('artifacts-yes-btn').innerHTML = '\u2B07 Yes, Download Now';
  document.getElementById('artifacts-no-btn').textContent = 'No, Skip';
  document.getElementById('artifacts-close-x').style.display = '';
  document.getElementById('artifacts-modal').style.display = 'flex';
}

function closeArtifactsModal() {
  if (artifactPollTimer) { clearInterval(artifactPollTimer); artifactPollTimer = null; }
  document.getElementById('artifacts-modal').style.display = 'none';
}

function startArtifactDownload() {
  var errEl = document.getElementById('artifacts-error');
  var yesBtn = document.getElementById('artifacts-yes-btn');
  errEl.style.display = 'none';
  yesBtn.disabled = true;
  yesBtn.innerHTML = '<span class="spinner"></span> Checking internet...';
  fetch('/api/download_artifacts', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({})})
    .then(function (r) { return r.json().then(function (d) { return {status: r.status, body: d}; }); })
    .then(function (res) {
      var d = res.body;
      if (res.status === 503 || d.no_internet) {
        // Device is not connected to the internet — show the error.
        errEl.innerHTML = '&#9888; ' + escHtml(d.error || 'The device is not connected to the internet.');
        errEl.style.display = 'block';
        yesBtn.disabled = false;
        yesBtn.innerHTML = '\u2B07 Retry Download';
        return;
      }
      if (d.error) {
        errEl.innerHTML = '&#9888; ' + escHtml(d.error);
        errEl.style.display = 'block';
        yesBtn.disabled = false;
        yesBtn.innerHTML = '\u2B07 Retry Download';
        return;
      }
      // Download started — switch to progress view and poll.
      document.getElementById('artifacts-actions').style.display = 'none';
      document.getElementById('artifacts-close-x').style.display = 'none';
      document.getElementById('artifacts-progress').style.display = 'block';
      pollArtifactProgress();
      artifactPollTimer = setInterval(pollArtifactProgress, 1500);
    })
    .catch(function (e) {
      errEl.innerHTML = '&#9888; Failed to reach server: ' + escHtml(String(e));
      errEl.style.display = 'block';
      yesBtn.disabled = false;
      yesBtn.innerHTML = '\u2B07 Retry Download';
    });
}

function pollArtifactProgress() {
  fetch('/api/artifact_progress')
    .then(function (r) { return r.json(); })
    .then(function (s) {
      var statusEl = document.getElementById('artifacts-status');
      var outEl = document.getElementById('artifacts-output');
      if (s.output) { outEl.textContent = s.output; outEl.scrollTop = outEl.scrollHeight; }
      if (s.phase === 'running') {
        statusEl.innerHTML = '<span class="spinner"></span> <span>' + escHtml(s.message || 'Downloading...') + '</span>';
      } else if (s.phase === 'completed') {
        if (artifactPollTimer) { clearInterval(artifactPollTimer); artifactPollTimer = null; }
        statusEl.innerHTML = '<span style="color:var(--green)">&#10004;</span> <span style="color:var(--green)">' + escHtml(s.message || 'Done.') + '</span>';
        showArtifactDoneButton();
      } else if (s.phase === 'error') {
        if (artifactPollTimer) { clearInterval(artifactPollTimer); artifactPollTimer = null; }
        statusEl.innerHTML = '<span style="color:var(--red)">&#10008;</span> <span style="color:var(--red)">' + escHtml(s.message || 'Failed.') + '</span>';
        showArtifactDoneButton();
      }
    })
    .catch(function () {});
}

function showArtifactDoneButton() {
  var actions = document.getElementById('artifacts-actions');
  actions.style.display = 'flex';
  document.getElementById('artifacts-yes-btn').style.display = 'none';
  var noBtn = document.getElementById('artifacts-no-btn');
  noBtn.textContent = 'Close';
  noBtn.className = 'btn-primary';
  document.getElementById('artifacts-close-x').style.display = '';
}

// ─── Init ────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', function() {
  loadDeviceInfo();
  loadScriptList();
  loadAppList();
  loadStatus();
  maybeShowWelcome();
  setInterval(loadDeviceInfo, 60000);
});

// Check if something is already running on page load
document.addEventListener('DOMContentLoaded', async function() {
  try {
    const r = await fetch('/api/progress');
    const p = await r.json();
    if (p.running) {
      showTab('terminal');
      showProgressPanel(p.current_app || 'Tests', p.total_apps);
      startProgressPolling();
      document.getElementById('run-app-btn').disabled = true;
      document.getElementById('run-all-btn').disabled = true;
    }
  } catch(e) {}
});
</script>
<!-- First-Run Onboarding / Welcome Modal -->
<div id="welcome-modal" style="display:none;position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,.8);z-index:10000;align-items:center;justify-content:center;padding:20px;">
  <div style="background:var(--surface);border:1px solid var(--accent);border-radius:14px;width:100%;max-width:680px;max-height:90vh;overflow-y:auto;box-shadow:0 12px 50px rgba(0,0,0,.6);">
    <div style="padding:20px 24px;border-bottom:1px solid var(--border);background:linear-gradient(135deg,rgba(0,120,212,.15),rgba(79,195,247,.06));border-radius:14px 14px 0 0;">
      <div style="display:flex;align-items:center;gap:12px;">
        <div style="width:46px;height:46px;border-radius:10px;background:var(--surface2);border:1.5px solid var(--accent);display:flex;align-items:center;justify-content:center;color:var(--accent2);font-size:24px;">&#9670;</div>
        <div>
          <div style="font-size:20px;font-weight:700;color:var(--text-bright);">Welcome to SampleX</div>
          <div style="font-size:12px;color:var(--accent2);">Qualcomm AI Sample Apps Automation Tool</div>
        </div>
      </div>
    </div>
    <div style="padding:20px 24px;">
      <p style="font-size:13px;color:var(--text);line-height:1.7;margin-bottom:16px;">
        SampleX lets you validate Qualcomm AI sample applications directly on the target device from your browser.
        You can run all 17 AI apps (or a single one) with one click, watch live progress, parse logs by severity,
        and export an executive report. Before you begin, please confirm the prerequisites below.
      </p>

      <div style="font-size:11px;text-transform:uppercase;letter-spacing:1px;color:var(--text-dim);font-weight:600;margin-bottom:10px;">Prerequisites Checklist</div>
      <label class="prereq-row" style="display:flex;align-items:flex-start;gap:10px;padding:10px 12px;background:var(--surface2);border:1px solid var(--border);border-radius:8px;margin-bottom:8px;cursor:pointer;">
        <input type="checkbox" class="prereq-chk" id="prereq-monitor" style="width:auto;margin-top:2px;"/>
        <span style="font-size:13px;color:var(--text);"><b>Display connected</b> &mdash; the device is connected to a monitor (HDMI/DP) so AI app output is visible.</span>
      </label>
      <label class="prereq-row" style="display:flex;align-items:flex-start;gap:10px;padding:10px 12px;background:var(--surface2);border:1px solid var(--border);border-radius:8px;margin-bottom:8px;cursor:pointer;">
        <input type="checkbox" class="prereq-chk" id="prereq-internet" style="width:auto;margin-top:2px;"/>
        <span style="font-size:13px;color:var(--text);"><b>Internet connected</b> &mdash; the device has a working internet connection (needed to download artifacts).</span>
      </label>
      <label class="prereq-row" style="display:flex;align-items:flex-start;gap:10px;padding:10px 12px;background:var(--surface2);border:1px solid var(--border);border-radius:8px;margin-bottom:8px;cursor:pointer;">
        <input type="checkbox" class="prereq-chk" id="prereq-artifacts" style="width:auto;margin-top:2px;"/>
        <span style="font-size:13px;color:var(--text);"><b>Prerequisites downloaded</b> &mdash; required models, labels and media files are present on the device.</span>
      </label>

      <div id="welcome-msg" style="display:none;font-size:11px;margin-top:6px;padding:8px 12px;border-radius:6px;"></div>

      <div style="display:flex;align-items:center;gap:10px;margin-top:18px;">
        <button class="btn-primary" id="welcome-ok-btn" onclick="welcomeProceed()" disabled>OK, Continue</button>
        <span style="font-size:11px;color:var(--text-dim);">Tick the first two boxes to continue.</span>
      </div>
    </div>
  </div>
</div>

<!-- Download Artifacts Modal -->
<div id="artifacts-modal" style="display:none;position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,.8);z-index:10000;align-items:center;justify-content:center;padding:20px;">
  <div style="background:var(--surface);border:1px solid var(--accent);border-radius:14px;width:100%;max-width:680px;max-height:90vh;overflow-y:auto;box-shadow:0 12px 50px rgba(0,0,0,.6);">
    <div style="padding:18px 22px;border-bottom:1px solid var(--border);background:var(--surface2);border-radius:14px 14px 0 0;display:flex;align-items:center;justify-content:space-between;">
      <div style="display:flex;align-items:center;gap:8px;font-size:15px;font-weight:700;color:var(--accent2);">&#11015; Download Artifacts</div>
      <button onclick="closeArtifactsModal()" id="artifacts-close-x" style="background:none;border:none;color:var(--text-dim);font-size:20px;cursor:pointer;padding:0 4px;line-height:1;">&times;</button>
    </div>
    <div style="padding:20px 22px;" id="artifacts-body">
      <p style="font-size:13px;color:var(--text);line-height:1.7;margin-bottom:16px;">
        Do you want to download the required artifacts (models, labels and media files) now?
        This runs <code style="color:var(--accent2);">download_artifacts.sh</code> on the device and requires an internet connection.
      </p>
      <div id="artifacts-progress" style="display:none;">
        <div class="exec-progress-message" id="artifacts-status"><span class="spinner"></span> <span>Preparing...</span></div>
        <div class="output-box" id="artifacts-output" style="margin-top:10px;max-height:260px;font-size:11px;"></div>
      </div>
      <div id="artifacts-error" style="display:none;margin-top:6px;padding:10px 14px;border-radius:8px;background:rgba(244,67,54,.08);border:1px solid rgba(244,67,54,.3);color:var(--red-light);font-size:12px;"></div>
      <div style="display:flex;gap:8px;margin-top:18px;" id="artifacts-actions">
        <button class="btn-success" id="artifacts-yes-btn" onclick="startArtifactDownload()">&#11015; Yes, Download Now</button>
        <button class="btn-outline" id="artifacts-no-btn" onclick="closeArtifactsModal()">No, Skip</button>
      </div>
    </div>
  </div>
</div>

<!-- QGenie Analysis Modal -->
<div id="qgenie-modal" style="display:none;position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,.7);z-index:9999;align-items:center;justify-content:center;padding:20px;" onclick="if(event.target===this)closeQGenieModal()">
  <div style="background:var(--surface);border:1px solid var(--accent);border-radius:12px;width:100%;max-width:700px;max-height:80vh;overflow-y:auto;box-shadow:0 8px 40px rgba(0,0,0,.5);">
    <div style="display:flex;align-items:center;justify-content:space-between;padding:14px 18px;border-bottom:1px solid var(--border);background:var(--surface2);border-radius:12px 12px 0 0;">
      <div style="display:flex;align-items:center;gap:8px;font-size:14px;font-weight:700;color:var(--accent2);">&#129302; QGenie AI Analysis</div>
      <button onclick="closeQGenieModal()" style="background:none;border:none;color:var(--text-dim);font-size:20px;cursor:pointer;padding:0 4px;line-height:1;">&times;</button>
    </div>
    <div id="qgenie-body" style="padding:18px;"></div>
  </div>
</div>
</body>
</html>"""


# ─── Bounded Thread-Pool HTTP Server ──────────────────────────────────────────
class ThreadedHTTPServer(socketserver.TCPServer):
    """
    Serve each HTTP request in a bounded thread pool (max 20 workers).

    Replaces the unbounded ThreadingMixIn which created one OS thread per
    request and could exhaust file descriptors / memory on embedded devices
    after ~20 minutes of continuous polling.
    """
    allow_reuse_address = True
    request_queue_size = 32

    # Maximum concurrent HTTP handler threads.  Keep low for embedded targets.
    _MAX_WORKERS = 20

    def __init__(self, server_address, RequestHandlerClass):
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=self._MAX_WORKERS,
            thread_name_prefix="http-worker",
        )
        super().__init__(server_address, RequestHandlerClass)

    # ── Override process_request to dispatch to the pool ──────────────────
    def process_request(self, request, client_address):
        """Submit the request to the thread pool instead of spawning a thread."""
        self._pool.submit(self._handle_in_thread, request, client_address)

    def _handle_in_thread(self, request, client_address):
        """Worker: finish the request and always close the socket."""
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)

    # ── Socket options ─────────────────────────────────────────────────────
    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except (OSError, AttributeError):
            pass
        super().server_bind()

    def get_request(self):
        """Accept connection and set a short per-connection timeout."""
        client_socket, client_address = super().get_request()
        client_socket.settimeout(60)  # 60 s — reduced from 120 s
        return client_socket, client_address

    # ── Error handling ─────────────────────────────────────────────────────
    def handle_error(self, request, client_address):
        """Suppress common client-disconnect errors; log unexpected ones."""
        exc_type = sys.exc_info()[0]
        if exc_type in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass  # Silently ignore client disconnects
        else:
            try:
                import traceback
                traceback.print_exc()
            except Exception:
                pass

    # ── Clean shutdown ─────────────────────────────────────────────────────
    def server_close(self):
        self._pool.shutdown(wait=False)
        super().server_close()


# ─── Main Entry Point ──────────────────────────────────────────────────────────
def main():
    # Try the configured port, then fallback to next available ports
    port = PORT
    httpd = None
    for attempt in range(10):
        try:
            httpd = ThreadedHTTPServer((HOST, port), AutomationHandler)
            break
        except OSError as e:
            if e.errno == 98 or "Address already in use" in str(e):  # EADDRINUSE
                print(f"[WARN] Port {port} is already in use, trying port {port + 1}...")
                port += 1
            else:
                raise
    if httpd is None:
        print(f"[ERROR] Could not find an available port (tried {PORT}-{port - 1}). Exiting.")
        sys.exit(1)

    local_ip = "0.0.0.0"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        pass

    # Signal handler for graceful shutdown (Ctrl+C / SIGTERM)
    def shutdown_handler(signum, frame):
        sig_name = signal.Signals(signum).name if hasattr(signal, 'Signals') else str(signum)
        print(f"\n[INFO] Received {sig_name}. Shutting down server...")
        # Shutdown in a separate thread to avoid deadlock
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    print("=" * 60)
    print("  SampleX")
    print("  Qualcomm AI Sample Apps Automation Tool")
    print("=" * 60)
    print(f"  Listening on : {HOST}:{port}")
    print(f"  Device IP    : {local_ip}")
    print(f"  Access URL   : http://{local_ip}:{port}")
    print(f"  Scripts dir  : {AUTOMATION_SCRIPTS_DIR}")
    print(f"  Log file     : {LOG_FILE}")
    print("=" * 60)
    print("  Open the URL above in your HOST machine browser.")
    print("  Press Ctrl+C to stop the server.")
    print("=" * 60)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        print("[INFO] Server stopped.")


if __name__ == "__main__":
    main()
