"""Telemetry and stats configuration."""

import os

from pydantic import Field

from .base import FrigateBaseModel

__all__ = ["TelemetryConfig", "StatsConfig"]


class StatsConfig(FrigateBaseModel):
    amd_gpu_stats: bool = Field(
        default=True,
        title="AMD GPU stats",
        description="Enable collection of AMD GPU statistics if an AMD GPU is present.",
    )
    intel_gpu_stats: bool = Field(
        default=True,
        title="Intel GPU stats",
        description="Enable collection of Intel GPU statistics if an Intel GPU is present.",
    )
    network_bandwidth: bool = Field(
        default=False,
        title="Network bandwidth",
        description="Enable per-process network bandwidth monitoring for camera ffmpeg processes and detectors (requires capabilities).",
    )
    intel_gpu_device: str | None = Field(
        default=None,
        title="Intel GPU device",
        description="PCI bus address or DRM device path (e.g. /dev/dri/card1) used to pin Intel GPU stats to a specific device when multiple are present.",
    )


class TelemetryConfig(FrigateBaseModel):
    analytics: bool = Field(
        default=False,
        title="Share anonymous analytics",
        description="Send one anonymous usage report a day: a random install identifier, the "
        "program version, install type, hardware, detectors, camera counts, enabled "
        "features and health. It is sent to the address set in the analytics address "
        "setting; nothing is sent unless this is on and that address is set.",
    )
    # the way to point analytics at your own collector before the analytics
    # address setting existed; it is read when a config is parsed, so a value
    # set in the container environment stays the default of this setting
    analytics_url: str = Field(
        default_factory=lambda: os.environ.get("FRIGATE_ANALYTICS_URL", ""),
        title="Analytics address",
        description="Where the daily usage report is sent. Empty by default: then no "
        "report can be sent at all, even when sharing is on. The "
        "FRIGATE_ANALYTICS_URL environment variable is the default. Set the "
        "address of your own collection server to use sharing.",
    )
    network_interfaces: list[str] = Field(
        default=[],
        title="Network interfaces",
        description="List of network interface name prefixes to monitor for bandwidth statistics.",
    )
    stats: StatsConfig = Field(
        default_factory=StatsConfig,
        title="System stats",
        description="Options to enable/disable collection of various system and GPU statistics.",
    )
    version_check: bool = Field(
        default=False,
        title="Version check",
        description="Enable an outbound check for a newer version. While on, the system "
        "contacts api.github.com, which learns the site's address and the fact that it "
        "runs; no video or configuration is sent. Off by default for sold systems.",
    )
