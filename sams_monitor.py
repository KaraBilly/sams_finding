#!/usr/bin/env python3
"""山姆降价监控定时任务入口；实现见 sams/ 包。"""

import sys

from sams.runner import main

if __name__ == "__main__":
    sys.exit(main())
