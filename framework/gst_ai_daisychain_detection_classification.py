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
    OUTPUT_FILE)
from framework.config import write_config
from framework.config import run_app
APP_NAME = ["gst-ai-daisychain-detection-classification"]

daisychain_detection_classification_configs = [
    {"camera": PRIMARY_CAMERA, "classification-runtime":"dsp", "detection-runtime":"dsp", "ml-framework": "tflite", "output-type": "waylandsink"},
    {"camera": PRIMARY_CAMERA, "classification-runtime":"dsp", "detection-runtime":"dsp", "ml-framework": "tflite", "output-type": "filesink"},
    {"input-file": INPUT_FILE_PATH, "classification-runtime": "dsp", "detection-runtime": "dsp", "ml-framework": "tflite", "output-type": "waylandsink"}
]

def run():
    for i, name in enumerate(APP_NAME):
        index = 0
        os.makedirs(name, exist_ok=True)
        for cfg in daisychain_detection_classification_configs:
            log_filename = ""
            file_name = ""
            camera_src = ""
            config_filename = ""
            camera_type = ""
            classification_runtime = ""
            index = index + 1
            classification_runtime = cfg.get("classification-runtime")
            ml_framework = cfg.get("ml-framework")
            output_type = cfg.get("output-type")
            file_source = cfg.get("input-file")
            camera_src = cfg.get("camera")
            if file_source :
                file_name = "file_source"
                config_filename = (
                    f"{name}_{file_name}_{classification_runtime}_{ml_framework}_{output_type}_{index}.json"
                )
                log_filename = (
                    f"{name}_{file_name}_{classification_runtime}_{ml_framework}_{output_type}_{index}.log"
                )
            else :
                if camera_src == PRIMARY_CAMERA:
                    camera_type = "primary_camera"
                    config_filename = (
                        f"{name}_{camera_type}_{classification_runtime}_{ml_framework}_{output_type}_{index}.json"
                    )
                    log_filename = (
                        f"{name}_{camera_type}_{classification_runtime}_{ml_framework}_{output_type}_{index}.log"
                    )
            config_path = os.path.join(name, config_filename)
            print(config_filename)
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