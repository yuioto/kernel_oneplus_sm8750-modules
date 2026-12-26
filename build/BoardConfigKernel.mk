# SPDX-License-Identifier: Apache-2.0
# Standard AOSP kernel prebuilt integration snippet for OnePlus Ace 5 Pro (PKR110 / hummer / SM8750)
# Strict GKI android18-7.3 (Linux 7.3.x)

ifndef TARGET_KERNEL_DIR
TARGET_KERNEL_DIR := $(patsubst %/,%,$(dir $(lastword $(MAKEFILE_LIST))))
endif

BOARD_BOOT_HEADER_VERSION := 4
BOARD_INCLUDE_DTB_IN_BOOTIMG := true
BOARD_PREBUILT_DTBIMAGE_DIR := $(TARGET_KERNEL_DIR)/dtbs
BOARD_PREBUILT_DTBOIMAGE := $(TARGET_KERNEL_DIR)/dtbo.img
TARGET_PREBUILT_KERNEL := $(TARGET_KERNEL_DIR)/Image

# GKI system_dlkm modules (from unmodified ACK android18-7.3)
BOARD_SYSTEM_KERNEL_MODULES := $(wildcard $(TARGET_KERNEL_DIR)/system_dlkm/lib/modules/*.ko)
BOARD_SYSTEM_KERNEL_MODULES_LOAD := $(strip $(shell cat $(TARGET_KERNEL_DIR)/system_dlkm/lib/modules/modules.load))
BOARD_SYSTEM_KERNEL_MODULES_BLOCKLIST_FILE := $(TARGET_KERNEL_DIR)/system_dlkm/lib/modules/modules.blocklist

# Stage-1 vendor_boot ramdisk modules (qcom-gki-compat.ko pinned first)
BOARD_VENDOR_RAMDISK_KERNEL_MODULES := $(wildcard $(TARGET_KERNEL_DIR)/vendor_boot/lib/modules/*.ko)
BOARD_VENDOR_RAMDISK_KERNEL_MODULES_LOAD := $(strip $(shell cat $(TARGET_KERNEL_DIR)/vendor_boot/lib/modules/modules.load))
BOARD_VENDOR_RAMDISK_KERNEL_MODULES_BLOCKLIST_FILE := $(TARGET_KERNEL_DIR)/vendor_boot/lib/modules/modules.blocklist

# Stage-2 vendor_dlkm modules
BOARD_VENDOR_KERNEL_MODULES := $(wildcard $(TARGET_KERNEL_DIR)/vendor_dlkm/lib/modules/*.ko)
BOARD_VENDOR_KERNEL_MODULES_LOAD := $(strip $(shell cat $(TARGET_KERNEL_DIR)/vendor_dlkm/lib/modules/modules.load))
BOARD_VENDOR_KERNEL_MODULES_BLOCKLIST_FILE := $(TARGET_KERNEL_DIR)/vendor_dlkm/lib/modules/modules.blocklist
