import subprocess
import datetime
import os
import json
import signal
import time
import shutil
import threading

CONFIG_DIR = "configs"
GST_DEBUG_LEVEL = "6"
_last_error_snippet = ""  # Holds short error info from the most recent run_app call

# ─── Stop Control & Running-Process Tracking ──────────────────────────────────
# These globals allow the web server's Stop button to (1) immediately send
# CTRL+C (SIGINT) to the currently running GStreamer process, and (2) prevent
# any further test cases from being launched once a stop has been requested.
_CURRENT_PROCESS = None              # subprocess.Popen of the in-flight test case
_CURRENT_PROCESS_LOCK = threading.Lock()
_STOP_REQUESTED = False              # True once the user clicks Stop
_STOP_LOCK = threading.Lock()


def request_stop():
    """Signal that execution should stop and immediately kill the running
    GStreamer process (if any) by sending CTRL+C (SIGINT) to its process group."""
    global _STOP_REQUESTED
    with _STOP_LOCK:
        _STOP_REQUESTED = True
    # Kill the currently running process group right away.
    with _CURRENT_PROCESS_LOCK:
        proc = _CURRENT_PROCESS
    if proc is not None and proc.poll() is None:
        try:
            # Send SIGINT (CTRL+C) to the whole process group.
            os.killpg(os.getpgid(proc.pid), signal.SIGINT)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        # Give it a moment to exit gracefully, then force-kill if needed.
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass


def clear_stop():
    """Reset the stop flag at the start of a new run."""
    global _STOP_REQUESTED
    with _STOP_LOCK:
        _STOP_REQUESTED = False


def is_stop_requested():
    """Return True if a stop has been requested."""
    with _STOP_LOCK:
        return _STOP_REQUESTED


def _register_process(proc):
    """Record the currently running subprocess so it can be killed on stop."""
    global _CURRENT_PROCESS
    with _CURRENT_PROCESS_LOCK:
        _CURRENT_PROCESS = proc


def _unregister_process():
    """Clear the running-process reference once a test case finishes."""
    global _CURRENT_PROCESS
    with _CURRENT_PROCESS_LOCK:
        _CURRENT_PROCESS = None
DURATION = 30
GRACEFUL_EXIT_DURATION = 40
INPUT_FILE_PATH = "/etc/media/video.mp4"
AUDIO_MP3_INPUT_FILE_PATH = "/etc/media/video-mp3.mp4"
AUDIO_FLAC_INPUT_FILE_PATH = "/etc/media/video-flac.mp4"
SUPER_RESOLUTION_ENCODE_PATH = "/etc/media/super_resolution.mp4"
PRIMARY_CAMERA = 0
SECONDARY_CAMERA = 1
OUTPUT_FILE = "status.json"

def get_target_device_type():
    try:
        # Run the command
        result = subprocess.run(
            ["uname", "-a"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )

        output = result.stdout.strip().lower()
        print("uname output:", output)

        # Check for keywords
        if "rb3" in output:
            return 0
        elif "9075" in output:
            return 1
        elif "8275" in output:
            return 2
        else:
            return -1  # Unknown device

    except Exception as e:
        print(f"Error running uname: {e}")
        return -1

def write_status_file(use_case_name, status):
    """Write status to JSON file."""

    entry = {
        "use_case_name": use_case_name,
        "status": status
    }

    # Include error snippet for failed test cases
    if status != "WORKING" and _last_error_snippet:
        entry["error"] = _last_error_snippet

    # If file exists, load existing data
    if os.path.exists(OUTPUT_FILE):
        with open(OUTPUT_FILE, "r") as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError:
                data = []
    else:
        data = []

    # Append new entry
    data.append(entry)

    # Write back to file
    with open(OUTPUT_FILE, "w") as f:
        json.dump(data, f, indent=4)

def write_config(config_path, config_data):
    """Write JSON config file."""
    with open(config_path, "w") as f:
        json.dump(config_data, f, indent=2)

def _extract_error_snippet(stderr_text, max_lines=5):
    """Extract a short error snippet from stderr for display."""
    global _last_error_snippet
    if not stderr_text:
        _last_error_snippet = ""
        return
    error_lines = []
    for line in stderr_text.splitlines():
        if any(keyword in line.lower() for keyword in ["error", "critical", "fatal", "invalid", "not found", "segmentation fault"]):
            error_lines.append(line.strip())
    if error_lines:
        _last_error_snippet = "\n".join(error_lines[:max_lines])
    else:
        # If no specific error keywords found, take last few lines of stderr
        all_lines = [l.strip() for l in stderr_text.splitlines() if l.strip()]
        _last_error_snippet = "\n".join(all_lines[-max_lines:]) if all_lines else ""

def _extract_fps_data(stderr_text):
    """Extract FPS values from fpsdisplaysink debug output in stderr."""
    import re
    fps_values = []
    if not stderr_text:
        return fps_values
    # Match fpsdisplaysink patterns like:
    # ... fpsdisplaysink ... current: 30.00, average: 29.85
    # or: last-message = rendered: 150, dropped: 0, current: 30.00, average: 29.85
    # or GStreamer debug format: fps:30.303156 droprate:0.000000 avg-fps:29.968512
    fps_pattern = re.compile(r'(?:current|fps)[:\s=]+(\d+\.?\d*)', re.IGNORECASE)
    avg_pattern = re.compile(r'(?:average|avg-fps)[:\s=]+(\d+\.?\d*)', re.IGNORECASE)
    for line in stderr_text.splitlines():
        if 'fpsdisplaysink' in line.lower() or 'fps' in line.lower():
            # Try to get average fps first
            avg_match = avg_pattern.search(line)
            if avg_match:
                try:
                    fps_values.append(float(avg_match.group(1)))
                except ValueError:
                    pass
            else:
                # Try current fps
                fps_match = fps_pattern.search(line)
                if fps_match:
                    try:
                        fps_values.append(float(fps_match.group(1)))
                    except ValueError:
                        pass
    return fps_values


def _extract_fps_from_gst_log(gst_log_path, max_samples=100):
    """Extract FPS values from the GStreamer debug log file (GST_DEBUG_FILE).

    When GST_DEBUG_FILE is set, fpsdisplaysink measurement lines go to the
    log file instead of stderr. This function reads the tail of the file and
    parses lines matching:
        fps:30.303156 droprate:0.000000 avg-fps:29.968512

    Returns a dict with keys: avg_fps, min_fps, max_fps, samples
    or an empty dict if no FPS data found.
    """
    import re
    if not gst_log_path or not os.path.isfile(gst_log_path):
        return {}

    _fps_re = re.compile(r'fps:([\d.]+)\s+droprate:[\d.]+\s+avg-fps:([\d.]+)')
    fps_instant_list = []  # instantaneous fps values (for min/max)
    fps_avg_list = []      # avg-fps values (for computing overall average)

    try:
        # Read from the beginning — FPS lines (~1/sec) are spread throughout
        # the file. With GST_DEBUG=6, files can be 50-200MB but we stop after
        # collecting max_samples FPS measurements.
        with open(gst_log_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if len(fps_avg_list) >= max_samples:
                    break
                m = _fps_re.search(line)
                if m:
                    try:
                        fps_instant_list.append(float(m.group(1)))
                        fps_avg_list.append(float(m.group(2)))
                    except ValueError:
                        pass
    except Exception:
        return {}

    if not fps_avg_list:
        return {}

    return {
        "avg_fps": sum(fps_avg_list) / len(fps_avg_list),
        "min_fps": min(fps_instant_list) if fps_instant_list else fps_avg_list[0],
        "max_fps": max(fps_instant_list) if fps_instant_list else fps_avg_list[0],
        "samples": len(fps_avg_list),
    }


def run_app(command, duration_sec, use_case_name, log_file):
    global _last_error_snippet

    # ── Honor stop request: do NOT launch new processing once stopped ──────
    if is_stop_requested():
        print(f"Stop requested — skipping test case: {use_case_name}")
        return

    start_time = datetime.datetime.now()
    env = os.environ.copy()
    env["GST_DEBUG"] = GST_DEBUG_LEVEL

    # Redirect GStreamer debug output to a per-test-case file so the
    # Log Parser can show structured ERROR / WARN lines from GStreamer.
    # File is placed alongside the framework log file with a _gst.log suffix.
    gst_debug_file = log_file.replace(".log", "_gst.log")
    env["GST_DEBUG_FILE"] = gst_debug_file

    status = ""
    stderr = ""
    _last_error_snippet = ""

    with open(log_file, "a") as log:
        log.write("\n" + "=" * 80 + "\n")
        log.write(f"Command       : {command}\n")
        log.write(f"GST_DEBUG     : {GST_DEBUG_LEVEL}\n")
        log.write(f"GST_DEBUG_FILE: {gst_debug_file}\n")
        log.write(f"Start Time    : {start_time}\n")
        log.write(f"Max Duration  : {duration_sec} seconds\n")
        log.write("=" * 80 + "\n")

        print(f"\nStarting: {command}")
        print(f"  GST_DEBUG_FILE → {gst_debug_file}")

        try:
            process = subprocess.Popen(
                command,
                shell=True,
                stdout=subprocess.DEVNULL,  # Ignore stdout
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                preexec_fn=os.setsid
            )

            # Register so the Stop button can send CTRL+C to this process group.
            _register_process(process)

            try:
                _, stderr = process.communicate(timeout=duration_sec)
                # If the user clicked Stop, the process was killed externally —
                # record it as STOPPED rather than a genuine failure.
                if is_stop_requested():
                    status = "STOPPED"
                    _last_error_snippet = "Execution stopped by user (CTRL+C sent)"
                    print("STOPPED BY USER (process terminated)")
                    write_status_file(use_case_name, status)
                else:
                    status = "NOT WORKING"
                    print("FAILED RUNNING WITHIN SET DURATION")
                    _extract_error_snippet(stderr)
                    write_status_file(use_case_name, status)

            except subprocess.TimeoutExpired:
                print("Timeout reached → Sending Ctrl+C (SIGINT)")
                os.killpg(os.getpgid(process.pid), signal.SIGINT)

                try:
                    _, stderr = process.communicate(timeout=GRACEFUL_EXIT_DURATION)
                    error_msg = "ERROR: Failed to transition to PAUSED state!"

                    if error_msg in stderr:
                        print("Sample app failed to run")
                        status = "NOT WORKING"
                        _extract_error_snippet(stderr)
                        write_status_file(use_case_name, status)
                    else:
                        status = "WORKING"
                        _last_error_snippet = ""
                        print("GRACEFULLY EXITED after CTRL+C")
                        write_status_file(use_case_name, status)
                except subprocess.TimeoutExpired:
                    status = "NOT WORKING"
                    _last_error_snippet = "Process did not exit after SIGINT (timeout)"
                    print("SIGINT sent but process did not exit")
                    write_status_file(use_case_name, status)
            finally:
                # Always clear the running-process reference for this test case.
                _unregister_process()

        except Exception as e:
            _unregister_process()
            status = "NOT WORKING"
            _last_error_snippet = str(e)
            write_status_file(use_case_name, status)
            print(f"Error while running {command}: {e}")
            # Don't return early — fall through to write FPS/error sections
            # so the log file is always complete for report parsing.
            log.write(f"End Time      : {datetime.datetime.now()}\n")
            log.write(f"\n----- FPS DATA -----\n")
            log.write(f"No FPS data captured (process launch failed: {e})\n")
            log.write("\n----- ERROR LOGS -----\n")
            log.write(f"Exception: {e}\n")
            log.write("\n" + "=" * 80 + "\n")
            print(f"Error logs saved to {log_file}")
            return

        end_time = datetime.datetime.now()

        log.write(f"End Time      : {end_time}\n")

        # Extract and save FPS data from fpsdisplaysink.
        # Priority: 1) stderr (in case GST_DEBUG_FILE is not redirecting)
        #           2) the _gst.log file (where GST_DEBUG_FILE sends output)
        fps_values = _extract_fps_data(stderr) if stderr else []
        fps_source = ""
        if fps_values:
            # Take up to 50 samples for averaging
            samples = fps_values[:50] if len(fps_values) > 50 else fps_values
            avg_fps = sum(samples) / len(samples)
            fps_source = "stderr"
            log.write(f"\n----- FPS DATA -----\n")
            log.write(f"FPS Source    : stderr\n")
            log.write(f"FPS Samples   : {len(samples)}\n")
            log.write(f"Average FPS   : {avg_fps:.2f}\n")
            log.write(f"Min FPS       : {min(samples):.2f}\n")
            log.write(f"Max FPS       : {max(samples):.2f}\n")
        else:
            # stderr didn't have FPS data — try the GST_DEBUG_FILE log
            # (fpsdisplaysink measurements are redirected there)
            gst_fps = _extract_fps_from_gst_log(gst_debug_file)
            if gst_fps:
                fps_source = "gst_debug_file"
                log.write(f"\n----- FPS DATA -----\n")
                log.write(f"FPS Source    : {gst_debug_file}\n")
                log.write(f"FPS Samples   : {gst_fps['samples']}\n")
                log.write(f"Average FPS   : {gst_fps['avg_fps']:.2f}\n")
                log.write(f"Min FPS       : {gst_fps['min_fps']:.2f}\n")
                log.write(f"Max FPS       : {gst_fps['max_fps']:.2f}\n")
            else:
                # Diagnostic: explain why no FPS found
                gst_exists = os.path.isfile(gst_debug_file)
                gst_size = os.path.getsize(gst_debug_file) if gst_exists else 0
                log.write(f"\n----- FPS DATA -----\n")
                log.write(f"FPS Source    : NONE\n")
                log.write(f"GST_DEBUG_FILE exists: {gst_exists}\n")
                log.write(f"GST_DEBUG_FILE size  : {gst_size} bytes\n")
                log.write(f"stderr length : {len(stderr) if stderr else 0}\n")
                log.write("No FPS data captured (fpsdisplaysink not detected in stderr or gst log)\n")
                print(f"  [FPS DEBUG] GST_DEBUG_FILE exists={gst_exists}, size={gst_size}, stderr_len={len(stderr) if stderr else 0}")

        # Filter only error logs
        log.write("\n----- ERROR LOGS -----\n")

        if stderr:
            error_lines = []
            for line in stderr.splitlines():
                if any(keyword in line.lower() for keyword in ["error", "critical", "fatal", "invalid", "not found", "segmentation fault"]):
                    error_lines.append(line)

            if error_lines:
                log.write("\n".join(error_lines) + "\n")
            else:
                log.write("No ERROR logs found\n")
        else:
            log.write("No STDERR output (all output redirected to GST_DEBUG_FILE)\n")

        log.write("\n" + "=" * 80 + "\n")

        print(f"Error logs saved to {log_file}")
        if fps_source:
            print(f"  FPS extracted from: {fps_source}")
