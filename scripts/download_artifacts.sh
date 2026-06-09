#!/bin/bash
# Download AI Sample Apps models and artifacts
# This script downloads all required models and dependencies for running
# Qualcomm AI Sample Applications.

set -e

echo "=== Downloading AI Sample Apps Artifacts ==="
echo "Working directory: /tmp/"

cd /tmp/

echo "Downloading download_artifacts.sh from GitHub..."
curl -L -O https://raw.githubusercontent.com/quic/sample-apps-for-qualcomm-linux/refs/heads/main/qualcomm-linux/scripts/download_artifacts.sh

chmod +x download_artifacts.sh

echo "Running download_artifacts.sh..."
./download_artifacts.sh

echo "=== Download complete ==="
