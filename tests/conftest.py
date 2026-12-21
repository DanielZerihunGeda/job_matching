"""Prevent app imports during pytest collection from exporting to a local Cloud project."""

import os

os.environ["OBSERVABILITY_TRACE_EXPORTER"] = "none"
