import os
import json
from framework.config import (
    CONFIG_DIR,
    GST_DEBUG_LEVEL,
    DURATION,
    GRACEFUL_EXIT_DURATION,
    INPUT_FILE_PATH,
    AUDIO_MP3_INPUT_FILE_PATH,
    AUDIO_FLAC_INPUT_FILE_PATH,
    PRIMARY_CAMERA,
    SECONDARY_CAMERA,
    OUTPUT_FILE)
from framework.config import write_config
from framework.config import run_app
APP_NAME = ["gst-ai-audio-classification"]

audio_classification_configs = [
    {"file-path": AUDIO_MP3_INPUT_FILE_PATH, "ml-framework": "tflite", "runtime": "cpu", "codec": "mp3"},
    {"file-path": AUDIO_MP3_INPUT_FILE_PATH, "ml-framework": "tflite", "runtime": "gpu", "codec": "mp3"},
    {"file-path": AUDIO_FLAC_INPUT_FILE_PATH, "ml-framework": "tflite", "runtime": "cpu", "codec": "flac"},
    {"file-path": AUDIO_FLAC_INPUT_FILE_PATH, "ml-framework": "tflite", "runtime": "gpu", "codec": "flac"}
]

def run():
    for i, name in enumerate(APP_NAME):
        index = 0
        os.makedirs(name, exist_ok=True)
        for cfg in audio_classification_configs:
            log_filename = ""
            file_name = ""
            runtime = ""
            codec = ""
            config_filename = ""
            index = index + 1
            ml_framework = cfg.get("ml-framework")
            file_source = cfg.get("file-path")
            runtime = cfg.get("runtime")
            codec = cfg.get("codec")
            if file_source :
                file_name = "file_source"
                config_filename = (
                    f"{name}_{file_name}_{ml_framework}_{runtime}_{codec}_{index}.json"
                )
                log_filename = (
                    f"{name}_{file_name}_{ml_framework}_{runtime}_{codec}_{index}.log"
                )
            config_path = os.path.join(name, config_filename)
            write_config(config_path, cfg)
            cmd = (
                f"{name} --config-file {config_path}"
            )
            run_app(
                cmd,
                DURATION,
                log_filename.removesuffix(".log"),
                os.path.join(name, log_filename)
            )