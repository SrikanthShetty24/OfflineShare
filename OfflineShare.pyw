"""Double-click this file to start Offline Share with no terminal window.

Needs Python installed (python.org). It opens the Offline Share window; closing the window stops sharing.
"""
import sys

import share

share.main(["app"] + sys.argv[1:])
