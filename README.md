# Qualcomm SampleX Automation Tool

> A lightweight Python web server (**zero external dependencies**) that runs on a **Qualcomm Yocto target device** and exposes a browser-based automation dashboard accessible from any **host machine** on the same network.

---

## Table of Contents

- [Features](#features)
- [UI Tabs](#ui-tabs)
- [File Structure](#file-structure)
- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [API Reference](#api-reference)
- [API Usage Examples](#api-usage-examples)
- [SOC ID Detection](#soc-id-detection)
- [AI Applications](#ai-applications-17-total)
- [Requirements](#requirements)
- [Troubleshooting](#troubleshooting)

---

## Features

| Feature | Description |
|---|---|
| **SOC ID Detection** | Automatic Qualcomm SoC identification (ID, name, family, revision, serial) |
| **Run All Applications** | Execute all 17 AI sample apps sequentially with combined results |
| **Run Individual Apps** | Select and run specific AI applications from a dropdown |
| **Test Results Dashboard** | Pass/fail metrics with progress bar and detailed results table |
| **Log Parser** | Parse and filter application logs by severity (ERROR, WARNING, INFO, DEBUG) |
| **Web Dashboard** | Enhanced dark-themed UI with modern design |
| **Remote Terminal** | Run any shell command on the target and see output instantly |
| **Script Editor** | Write, save, and run bash automation scripts from the browser |
| **Device Info Panel** | Live hostname, IP, CPU, memory, disk, and kernel info |
| **Zero Dependencies** | Uses only the Python 3 standard library — works on minimal Yocto images |

---

## UI Tabs

| Tab | Description |
|---|---|
| **Terminal** | Execute shell commands with configurable timeout |
| **Results** | View test results with pass/fail counts, pass rate, and progress bar |
| **Log Parser** | Browse application logs with severity filtering and app filtering |
| **Scripts** | Create, edit, and run automation scripts |
| **System Log** | View the automation command log |

---

## File Structure

```
SampleX/
├── server.py               ← Main web server with embedded UI
├── run_tests.py            ← Test runner (imports framework modules)
├── start_server.sh         ← Convenience start script
├── stop_server.sh          ← Stop background server
├── install_to_target.sh    ← Deploy files to target via SSH or ADB
├── framework/              ← AI application test modules
│   ├── __init__.py
│   ├── config.py           ← Shared config (duration, paths, status writer)
│   ├── gst_ai_audio_classification.py
│   ├── gst_ai_classification.py
│   ├── gst_ai_daisychain_detection_classification.py
│   ├── gst_ai_daisychain_detection_pose.py
│   ├── gst_ai_event_encoder.py
│   ├── gst_ai_face_detection.py
│   ├── gst_ai_face_recognition.py
│   ├── gst_ai_meta_data_parser.py
│   ├── gst_ai_monodepth.py
│   ├── gst_ai_multi_input_output_object_detection.py
│   ├── gst_ai_multistream_batch_inference.py
│   ├── gst_ai_multistream_inference.py
│   ├── gst_ai_object_detection.py
│   ├── gst_ai_parallel_inference.py
│   ├── gst_ai_pose_detection.py
│   ├── gst_ai_segmentation.py
│   └── gst_ai_superresolution.py
├── scripts/                ← Pre-built automation scripts
│   ├── download_artifacts.sh    ← Downloads AI models + labels + media to /etc/
│   ├── system_info.sh
│   ├── device_test.sh
│   ├── network_check.sh
│   ├── gpio_test.sh
│   └── qgenie_network_diag.sh
└── README.md
```

### Generated / Downloaded Artifacts (not checked in)

The repository ships **only source code**. The following paths are produced at runtime and are intentionally absent from the source tree — they are recreated automatically as the system is used:

| Path | Created By | Purpose |
|---|---|---|
| `labels/` | `scripts/download_artifacts.sh` | Local copy of AI model label files. The runtime path consumed by the framework on-target is **`/etc/labels/`**, not this folder. |
| `gst-ai-<app>/` (one per AI app run) | Each test run via `framework/gst_ai_*.py` | Per-test-case `.log` and `.json` outputs. Scanned by `server.py` to populate the *Results* and *Log Parser* tabs. |
| `results_history/` | `server.py` (auto-created via `os.makedirs(..., exist_ok=True)`) | Persisted history of recent test runs, surfaced under the *Results → History* dropdown. |
| `status.json` | `framework/config.py` (`write_status_file`) | Latest run's pass/fail summary consumed by `/api/status`. |
| `automation.log` | `server.py` | Persistent system/command log shown in the *System Log* tab. |

`server.py` guards every read of these paths with `os.path.isdir()` / `os.path.isfile()` checks, so the dashboard works correctly on a fresh checkout even before any tests have been run or artifacts downloaded.

---

## Prerequisites

> **First-run prerequisite:** The AI sample apps require models, labels, and media files under `/etc/models/`, `/etc/labels/`, and `/etc/media/` on the **target device**. Run `scripts/download_artifacts.sh` once on the target (or click **Download Artifacts** in the onboarding dialog) before executing any AI test cases.

![Prerequisites onboarding dialog — first screen shown when accessing the server](images/prerequisites.png)

---

## Quick Start

### Step 1 — Copy files to the Yocto target

```bash
# Via SSH/SCP
scp -r SampleX/ root@<target-ip>:/opt/automation/

# Via ADB
adb push SampleX/ /opt/automation/
```

### Step 2 — Start the server on the target device

```bash
ssh root@<target-ip>
cd /opt/automation
python3 server.py
```

The server will print:

```
============================================================
  Sample Apps Automation Tool
  Qualcomm AI Engine — Target Device Server
============================================================
  Listening on : 0.0.0.0:8080
  Device IP    : 192.168.1.100
  Access URL   : http://192.168.1.100:8080
============================================================
```

### Step 3 — Open the dashboard in your host browser

Navigate to `http://<target-ip>:8080`

Once the prerequisites are completed (first two options selected in the onboarding dialog), the main automation dashboard loads:

![Landing page — main automation dashboard after prerequisites are fulfilled](images/Landing.png)

### Step 4 — Start automation testing

Follow the web interface to trigger test runs, view results, and parse logs.

After running the test cases, the results dashboard displays pass/fail metrics:

![Test results dashboard — pass/fail summary after running AI test cases](images/test_result.png)

---

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Web dashboard UI |
| `GET` | `/api/info` | Device + SOC info (JSON) |
| `GET` | `/api/soc` | SOC information only |
| `GET` | `/api/apps` | List AI application names |
| `GET` | `/api/scripts` | List automation scripts |
| `GET` | `/api/status` | Test results from `status.json` |
| `GET` | `/api/log?lines=N` | Last N lines of the automation log |
| `GET` | `/api/app_logs?app=X&severity=Y` | Parsed application logs with filtering |
| `GET` | `/api/log_files` | List available log files by app |
| `POST` | `/api/run` | Run a shell command |
| `POST` | `/api/run_app` | Run a specific AI application module |
| `POST` | `/api/run_all_apps` | Run all 17 AI applications sequentially |
| `POST` | `/api/run_script` | Run a saved script |
| `POST` | `/api/save_script` | Save a new script |

---

## API Usage Examples

### Run all AI applications

```bash
curl -s -X POST http://<target-ip>:8080/api/run_all_apps \
  -H "Content-Type: application/json" \
  -d '{}' | python3 -m json.tool
```

### Get SOC information

```bash
curl -s http://<target-ip>:8080/api/soc | python3 -m json.tool
```

### Get test results

```bash
curl -s http://<target-ip>:8080/api/status | python3 -m json.tool
```

### Get parsed application logs (errors only)

```bash
curl -s "http://<target-ip>:8080/api/app_logs?severity=ERROR&lines=100" | python3 -m json.tool
```

---

## SOC ID Detection

The tool automatically detects the Qualcomm SoC by checking the following sources in order:

1. `/sys/devices/soc0/soc_id` (standard Qualcomm sysfs path)
2. `/sys/devices/soc0/machine`, `family`, `revision`, `serial_number`
3. `/proc/cpuinfo` Hardware field
4. Kernel version string patterns (`qcm`, `qcs`, `sa`, `rb`)

**Known SOC ID mappings:**

| SOC ID | Name |
|---|---|
| 356 | QCS8300 |
| 377 | QCS8275 |
| 568 | QCS9075 |
| 475 | QCS6490 |
| 519 | QCS5430 |

---

## AI Applications (17 total)

| Application | Description |
|---|---|
| `gst-ai-audio-classification` | Audio classification inference |
| `gst-ai-classification` | Image classification |
| `gst-ai-daisychain-detection-classification` | Chained detection + classification |
| `gst-ai-daisychain-detection-pose` | Chained detection + pose estimation |
| `gst-ai-event-encoder` | Event-based encoding |
| `gst-ai-face-detection` | Face detection |
| `gst-ai-face-recognition` | Face recognition |
| `gst-ai-meta-data-parser` | Metadata parsing |
| `gst-ai-monodepth` | Monocular depth estimation |
| `gst-ai-multi-input-output-object-detection` | Multi I/O object detection |
| `gst-ai-multistream-batch-inference` | Multi-stream batch inference |
| `gst-ai-multistream-inference` | Multi-stream inference |
| `gst-ai-object-detection` | Object detection |
| `gst-ai-parallel-inference` | Parallel inference pipelines |
| `gst-ai-pose-detection` | Pose detection/estimation |
| `gst-ai-segmentation` | Semantic segmentation |
| `gst-ai-superresolution` | Super resolution |

---

## Requirements

| Requirement | Notes |
|---|---|
| Python 3.x | Standard library only — no `pip` installs needed |
| Bash | Required for `.sh` scripts |
| Network connection | Between target device and host machine |
| Port 8080 open | Or change `PORT` in `server.py` |

---

## Troubleshooting

| Problem | Solution |
|---|---|
| `python3: not found` | Use `python` instead, or add `python3` to your Yocto image |
| `Address already in use` | Change `PORT` in `server.py` or kill the existing process |
| Cannot reach dashboard from host | Check IP address; ensure both devices are on the same network/subnet |
| SOC ID shows N/A | Normal on non-Qualcomm devices; check `/sys/devices/soc0/` on the target |
| Scripts not executing | Run `chmod +x scripts/*.sh` on the target |