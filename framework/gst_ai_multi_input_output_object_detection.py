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
APP_NAME = ["gst-ai-multi-input-output-object-detection"]

multi_input_output_configs = [
    {"input-file-path": [        
            "/etc/media/video1.mp4",
            "/etc/media/video2.mp4",
            "/etc/media/video3.mp4",
            "/etc/media/video4.mp4",
            "/etc/media/video5.mp4",
            "/etc/media/video6.mp4"
        ], "ml-framework": "tflite", "output-display": "true"},
    {"input-file-path": [        
            "/etc/media/video1.mp4",
            "/etc/media/video2.mp4",
            "/etc/media/video3.mp4",
            "/etc/media/video4.mp4",
            "/etc/media/video5.mp4",
            "/etc/media/video6.mp4"
        ], "ml-framework": "tflite", "output-file-path": "/etc/media/output_multi_input_output.mp4"}
]

def run():
    for i, name in enumerate(APP_NAME):
        index = 0
        os.makedirs(name, exist_ok=True)
        for cfg in multi_input_output_configs:
            log_filename = ""
            file_name = ""
            config_filename = ""
            output_display = ""
            output_file_path = ""
            index = index + 1
            output_display = cfg.get("output-display")
            file_source = cfg.get("input-file-path")
            output_file_path = cfg.get("output-file-path")
            if file_source and output_display :
                file_name = "file_source"
                output_display = "waylandsink"
                config_filename = (
                    f"{name}_{file_name}_dsp_tflite_{output_display}_{index}.json"
                )
                log_filename = (
                    f"{name}_{file_name}_dsp_tflite_{output_display}_{index}.log"
                )
            elif file_source and output_file_path:
                file_name = "file_source"
                output_file_path = "filesink"
                config_filename = (
                    f"{name}_{file_name}_dsp_tflite_{output_file_path}_{index}.json"
                )
                log_filename = (
                    f"{name}_{file_name}_dsp_tflite_{output_file_path}_{index}.log"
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