#
# Copyright (c) 2026, Jayanng
#
# SPDX-License-Identifier: BSD-2-Clause
#

"""Live-test key resolution from the environment only."""

import os


def resolve_live_api_key() -> str | None:
    """Return ``GMI_CLOUD_API_KEY`` from the environment, if set."""
    return os.environ.get("GMI_CLOUD_API_KEY") or None
