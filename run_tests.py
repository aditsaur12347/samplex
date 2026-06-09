import subprocess
import datetime
import os
import json
import signal
import time
import shutil

from framework.config import (
    CONFIG_DIR,
    GST_DEBUG_LEVEL,
    DURATION,
    GRACEFUL_EXIT_DURATION,
    INPUT_FILE_PATH,
    PRIMARY_CAMERA,
    SECONDARY_CAMERA,
    OUTPUT_FILE)

from framework import gst_ai_classification
from framework import gst_ai_pose_detection
from framework import gst_ai_monodepth
from framework import gst_ai_segmentation
from framework import gst_ai_object_detection
from framework import gst_ai_parallel_inference
from framework import gst_ai_face_detection
from framework import gst_ai_face_recognition
from framework import gst_ai_audio_classification
from framework import gst_ai_meta_data_parser
from framework import gst_ai_event_encoder
from framework import gst_ai_daisychain_detection_classification
from framework import gst_ai_daisychain_detection_pose
from framework import gst_ai_multi_input_output_object_detection
from framework import gst_ai_multistream_inference
from framework import gst_ai_multistream_batch_inference
from framework import gst_ai_superresolution

def main():
    if os.path.exists(OUTPUT_FILE):
        os.remove(OUTPUT_FILE)
    #gst_ai_classification.run()
    #gst_ai_pose_detection.run()
    #gst_ai_monodepth.run()
    #gst_ai_segmentation.run()
    #gst_ai_object_detection.run()
    #gst_ai_parallel_inference.run()
    #gst_ai_face_detection.run()
    #gst_ai_audio_classification.run()
    #gst_ai_meta_data_parser.run()
    #gst_ai_event_encoder.run()
    #gst_ai_daisychain_detection_classification.run()
    #gst_ai_daisychain_detection_pose.run()
    #gst_ai_multi_input_output_object_detection.run()
    #gst_ai_multistream_inference.run()
    #gst_ai_multistream_batch_inference.run()
    gst_ai_superresolution.run()

if __name__ == "__main__":
    main()

