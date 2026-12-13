"""Единая точка входа в labframework."""

import asyncio
import sys

from Interfaces.Main import Interface


def main() -> int:
    try:
        return asyncio.run(Interface().Run())
    except asyncio.CancelledError:
        return 1


if __name__ == '__main__':
    sys.exit(main())
