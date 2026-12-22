# -*- coding: utf-8 -*-
#
# This file is part of the PrevacBridge project
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

"""PrevacBridge

Read-only mirror, in the laboratory's Tango, of the Prevac XPS.
"""

from . import release
from .PrevacBridge import PrevacXR40B, PrevacES40, PrevacEA15, main

__version__ = release.version
__version_info__ = release.version_info
__author__ = release.author
