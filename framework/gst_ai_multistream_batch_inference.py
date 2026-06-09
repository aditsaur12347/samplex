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
APP_NAME = ["gst-ai-multistream-batch-inference"]

DURATION = 45

multistream_batch_inference_configs = [
    {
        "output-type":"wayland",
        "pipeline-info":[
            {
                "id":0,
                "input-type":"file",
                "input-file-path": [
                {
                    "stream-0":"/etc/media/video.mp4",
                    "stream-1":"/etc/media/video.mp4",
                    "stream-2":"/etc/media/video.mp4",
                    "stream-3":"/etc/media/video.mp4"
                }
        ],
        "mlframework":"tflite",
        "model-path":"/etc/models/yolov8_det_quantized_batch4.tflite",
        "labels-path":"/etc/labels/yolov8.json",
        "post-process-plugin": "qtimlvdetection"
        }
    ]
    },
    {
        "output-type":"wayland",
        "pipeline-info":[
            {
                "id":0,
                "input-type":"file",
                "input-file-path": [
                {
                    "stream-0":"/etc/media/video.mp4",
                    "stream-1":"/etc/media/video.mp4",
                    "stream-2":"/etc/media/video.mp4",
                    "stream-3":"/etc/media/video.mp4"
                }
        ],
        "mlframework":"tflite",
        "model-path":"/etc/models/deeplabresnet50_batch4.tflite",
        "labels-path":"/etc/labels/deeplabv3_resnet50.json",
        "post-process-plugin": "qtimlvsegmentation"
        }
    ]
    }
]

def run():
    for i, name in enumerate(APP_NAME):
        index = 0
        os.makedirs(name, exist_ok=True)
        device_type = get_target_device_type()
        for cfg in multistream_batch_inference_configs:
            log_filename = ""
            file_name = ""
            config_filename = ""
            output_type = ""
            use_case = ""
            pipeline_id = ""
            ml_framework = ""
            stream_count = ""
            index = index + 1
            if device_type == 2 or device_type == 3 and index > 2:
                print("Monaco and Lemans support till four stream")
                break
            file_name = "file_source"
            output_type = cfg.get("output-type")
            pipeline_info = cfg.get("pipeline-info", [])
            for pipe in pipeline_info:
                pipeline_id = pipe.get("id", "unknown")
                ml_framework = pipe.get("mlframework")
                post_processing_plugin = pipe.get("post-process-plugin")
                if "qtimlvdetection" in post_processing_plugin:
                    use_case = "detection"
                elif "qtimlvsegmentation" in post_processing_plugin:
                    use_case = "segmentation"
                if pipeline_id == 0:
                    stream_count = "four_stream"
                elif pipeline_id == 1:
                    stream_count = "eight_stream"
            config_filename = (
                f"{name}_{stream_count}_{file_name}_{use_case}_dsp_{ml_framework}_{output_type}_{index}.json"
            )
            log_filename = (
                f"{name}_{stream_count}_{file_name}_{use_case}_dsp_{ml_framework}_{output_type}_{index}.log"
            )
            config_path = os.path.join(name, config_filename)
            write_config(config_path, cfg)
            cmd = (
                f"{name} --config-file {config_path}"
            )
            run_app (
                cmd,
                DURATION,
                log_filename.removesuffix(".log"),
                os.path.join(name, log_filename)
            )