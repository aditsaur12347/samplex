#!/bin/bash
# ─────────────────────────────────────────────────────────────
# GPIO / Peripheral Test Script - Qualcomm Yocto Target
# ─────────────────────────────────────────────────────────────

echo "============================================"
echo "  GPIO & PERIPHERAL CHECK"
echo "  $(date)"
echo "============================================"

echo ""
echo "── GPIO Sysfs ───────────────────────────────"
if [ -d /sys/class/gpio ]; then
  echo "GPIO sysfs available"
  ls /sys/class/gpio/
else
  echo "GPIO sysfs not available (/sys/class/gpio missing)"
fi

echo ""
echo "── I2C Buses ────────────────────────────────"
if ls /dev/i2c-* >/dev/null 2>&1; then
  ls -la /dev/i2c-*
  for bus in /dev/i2c-*; do
    busnum=$(echo "$bus" | grep -o '[0-9]*$')
    echo "  Scanning $bus (bus $busnum)..."
    i2cdetect -y "$busnum" 2>/dev/null || echo "  i2cdetect not available"
  done
else
  echo "No I2C buses found"
fi

echo ""
echo "── SPI Devices ──────────────────────────────"
if ls /dev/spidev* >/dev/null 2>&1; then
  ls -la /dev/spidev*
else
  echo "No SPI devices found"
fi

echo ""
echo "── UART / Serial Ports ──────────────────────"
if ls /dev/ttyS* /dev/ttyUSB* /dev/ttyAMA* /dev/ttyHS* >/dev/null 2>&1; then
  ls -la /dev/ttyS* /dev/ttyUSB* /dev/ttyAMA* /dev/ttyHS* 2>/dev/null
else
  echo "No serial ports found"
fi

echo ""
echo "── USB Devices ──────────────────────────────"
lsusb 2>/dev/null || cat /sys/kernel/debug/usb/devices 2>/dev/null || echo "USB info not available"

echo ""
echo "── PCI/PCIe Devices ─────────────────────────"
lspci 2>/dev/null || echo "lspci not available"

echo ""
echo "── Loaded Kernel Modules ────────────────────"
lsmod 2>/dev/null | head -30 || echo "lsmod not available"

echo ""
echo "── Video Devices ────────────────────────────"
ls -la /dev/video* 2>/dev/null || echo "No video devices found"

echo ""
echo "── Audio Devices ────────────────────────────"
ls -la /dev/snd/ 2>/dev/null || echo "No audio devices found"
aplay -l 2>/dev/null || echo "aplay not available"

echo ""
echo "============================================"
echo "  END OF GPIO & PERIPHERAL CHECK"
echo "============================================"
