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
APP_NAME = ["gst-ai-object-detection"]

detection_configs = [
    {"runtime": "dsp", "camera": PRIMARY_CAMERA, "ml-framework": "tflite", "output-type": "waylandsink", "yolo-model-type":"yolox"},
    {"runtime": "dsp", "camera": SECONDARY_CAMERA, "ml-framework": "tflite", "output-type": "waylandsink", "yolo-model-type":"yolox"},
    {"runtime": "dsp", "file-path": INPUT_FILE_PATH, "ml-framework": "tflite", "output-type": "waylandsink", "yolo-model-type":"yolox"},
    {"runtime": "dsp", "camera": PRIMARY_CAMERA, "ml-framework": "tflite", "output-type": "filesink", "yolo-model-type":"yolox"},
    {"runtime": "dsp", "camera": SECONDARY_CAMERA, "ml-framework": "tflite", "output-type": "filesink", "yolo-model-type":"yolox"},
    {"runtime": "dsp", "file-path": INPUT_FILE_PATH, "ml-framework": "tflite", "output-type": "filesink", "yolo-model-type":"yolox"}
]

def run():
    for i, name in enumerate(APP_NAME):
        index = 0
        os.makedirs(name, exist_ok=True)
        for cfg in detection_configs:
            log_filename = ""
            file_name = ""
            camera_src = ""
            config_filename = ""
            camera_type = ""
            index = index + 1
            runtime = cfg.get("runtime")
            ml_framework = cfg.get("ml-framework")
            output_type = cfg.get("output-type")
            file_source = cfg.get("file-path")
            camera_src = cfg.get("camera")
            if file_source :
                file_name = "file_source"
                config_filename = (
                    f"{name}_{file_name}_{runtime}_{ml_framework}_{output_type}_{index}.json"
                )
                log_filename = (
                    f"{name}_{file_name}_{runtime}_{ml_framework}_{output_type}_{index}.log"
                )
            else :
                if camera_src == PRIMARY_CAMERA:
                    camera_type = "primary_camera"
                    config_filename = (
                        f"{name}_{camera_type}_{runtime}_{ml_framework}_{output_type}_{index}.json"
                    )
                    log_filename = (
                        f"{name}_{camera_type}_{runtime}_{ml_framework}_{output_type}_{index}.log"
                    )
                elif camera_src == SECONDARY_CAMERA:
                    camera_type = "secondary_camera"
                    config_filename = (
                        f"{name}_{camera_type}_{runtime}_{ml_framework}_{output_type}_{index}.json"
                    )
                    log_filename = (
                        f"{name}_{camera_type}_{runtime}_{ml_framework}_{output_type}_{index}.log"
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