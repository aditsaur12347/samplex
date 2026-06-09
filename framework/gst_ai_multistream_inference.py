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
from framework.config import get_target_device_type
APP_NAME = ["gst-ai-multistream-inference"]

DURATION = 45

multistream_inference_configs = [
    {
        "input-file-path":
            [
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4"
           ],
        "model": "/etc/models/yolox_quantized.tflite",
        "labels": "/etc/labels/yolox.json",
        "output-display": "true",
        "use-case": 0
    },
    {
        "input-file-path":
            [
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4"
            ],

        "model": "/etc/models/inception_v3_quantized.tflite",
        "labels": "/etc/labels/classification.json",
        "output-display": "true",
        "use-case":1
    },
    {
        "input-file-path":
            [
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4"
           ],
        "model": "/etc/models/yolox_quantized.tflite",
        "labels": "/etc/labels/yolox.json",
        "output-display": "true",
        "use-case": 0
    },
    {
        "input-file-path":
            [
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4"
           ],
        "model": "/etc/models/yolox_quantized.tflite",
        "labels": "/etc/labels/yolox.json",
        "output-display": "true",
        "use-case": 0
    },
    {
        "input-file-path":
            [
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4",
                "/etc/media/video.mp4"
           ],
        "model": "/etc/models/yolox_quantized.tflite",
        "labels": "/etc/labels/yolox.json",
        "output-display": "true",
        "use-case": 0
    }
]

def stream_count_fun(index):
    if index<=2:
        stream_count = "eight_stream"
    if index == 3:
        stream_count = "sixteen_stream"
    if index == 4:
        stream_count = "twenty_four_stream"
    if index == 5:
        stream_count = "thirty_two_stream"
    return stream_count

def run():
    for i, name in enumerate(APP_NAME):
        index = 0
        os.makedirs(name, exist_ok=True)
        device_type = get_target_device_type()
        for cfg in multistream_inference_configs:
            if device_type == 0 and index > 1:
                print("Kodiak Supports only 8 stream")
                break
            if device_type == 2 and index > 2:
                print("Monaco Supports only 16 stream")
                break
            log_filename = ""
            stream_count = ""
            file_name = ""
            config_filename = ""
            output_display = ""
            use_case = ""
            index = index + 1
            output_display = cfg.get("output-display")
            file_source = cfg.get("input-file-path")
            use_case = cfg.get("use-case")
            if use_case == 0:
                use_case = "object_detection"
            elif use_case == 1:
                use_case = "object_classification"
            stream_count = stream_count_fun(index)
            if file_source and output_display :
                file_name = "file_source"
                output_display = "waylandsink"
                config_filename = (
                    f"{name}_{file_name}_{stream_count}_{use_case}_dsp_tflite_{output_display}_{index}.json"
                )
                log_filename = (
                    f"{name}_{file_name}_{stream_count}_{use_case}_dsp_tflite_{output_display}_{index}.log"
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