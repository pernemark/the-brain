"""The first process of the test container: the service with the hook child (M07-16).

``--no-kill``: ``os.kill`` does nothing in this process, so something stays.
"""

import os
import sys

from brain.extraction import office_service
from brain.extraction.docling_extractor import CHILD_COMMAND

if "--no-kill" in sys.argv:
    os.kill = lambda *arguments: None
office_service.main((*CHILD_COMMAND[:-2], "/hooks/child.py"))
