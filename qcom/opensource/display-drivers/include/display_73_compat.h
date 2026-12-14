/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * Linux 7.3 compatibility helpers for Qualcomm SM8750 display-drivers OOT build
 * against unmodified Strict GKI android18-7.3.
 */
#ifndef __DISPLAY_73_COMPAT_H__
#define __DISPLAY_73_COMPAT_H__

#include <linux/vmalloc.h>
#include <drm/drm_print.h>
#include <soc/oplus/oplus_trackpoint_report.h>

#ifndef EXCEPTION_TRACKPOINT_REPORT
#define EXCEPTION_TRACKPOINT_REPORT(fmt, ...)	do {} while (0)
#endif

#ifndef INFO_TRACKPOINT_REPORT
#define INFO_TRACKPOINT_REPORT(fmt, ...)	do {} while (0)
#endif

#endif /* __DISPLAY_73_COMPAT_H__ */
