"""The name Cloud Trace lists an execution's spans under, whichever of the execution's processes recorded them.

The worker and the file channel's process (`file_channel_process`) each install a trace pipeline of their own, and
both install it under this name, so the spans of one execution read as one service's. The module imports nothing,
so that either process can read the name.
"""

from __future__ import annotations

SERVICE_NAME = 'themis-sandbox'
