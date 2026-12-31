# -*- coding: utf-8 -*-
#
# This file is part of the CopyMonitor project
#
#
#
# Distributed under the terms of the GPL license.
# See LICENSE.txt for more info.

"""CopyMonitor

Says when an instrument computer last copied its data to hematite.
"""

from . import release
from .CopyMonitor import CopyMonitor, main

__version__ = release.version
__version_info__ = release.version_info
__author__ = release.author
