# -*- coding: utf-8 -*-
"""Select Tools 包。"""
from .utils import logger, setup_logging  # noqa: F401

__version__ = "1.0.0"
__all__ = ["main", "__version__"]

from .main import main  # noqa: E402
