import os
import json
from framework.config import (
    CONFIG_DIR,
    GST_DEBUG_LEVEL,
    DURATION,
    GRACEFUL_EXIT_DURATION,
    INPUT_FILE_PATH,
    PRIMARY_CAMERA,
    SECONDARY_CAMERA,
    OUTPUT_FILE,
    SUPER_RESOLUTION_ENCODE_PATH)
from framework.config import write_config
from framework.config import run_app
APP_NAME = ["gst-ai-superresolution"]

superresolution_configs = [
    {"runtime": "dsp", "input-file-path": INPUT_FILE_PATH, "ml-framework": "tflite", "output-type": "waylandsink"},
    {"runtime": "dsp", "input-file-path": INPUT_FILE_PATH, "ml-framework": "tflite", "output-type": "filesink", "output-file-path": SUPER_RESOLUTION_ENCODE_PATH}
]

def run():
    for i, name in enumerate(APP_NAME):
        index = 0
        os.makedirs(name, exist_ok=True)
        for cfg in superresolution_configs:
            log_filename = ""
            file_name = ""
            config_filename = ""
            index = index + 1
            runtime = cfg.get("runtime")
            ml_framework = cfg.get("ml-framework")
            output_type = cfg.get("output-type")
            file_source = cfg.get("file-path")
            file_name = "file_source"
            config_filename = (
                f"{name}_{file_name}_{runtime}_{ml_framework}_{output_type}_{index}.json"
            )
            log_filename = (
                f"{name}_{file_name}_{runtime}_{ml_framework}_{output_type}_{index}.log"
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