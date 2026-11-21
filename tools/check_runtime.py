"""离线介质只包含 Windows AMD64 上的 CPython 3.12 依赖。"""

import sys
import sysconfig

if __name__ == "__main__":
    sys.exit(
        0
        if sys.implementation.name == "cpython"
        and sys.version_info[:2] == (3, 12)
        and sysconfig.get_platform() == "win-amd64"
        else 1
    )
