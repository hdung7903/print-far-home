"""python -m pfh_agent. Deliberately tiny: everything goes through bootstrap (see there)."""
import sys

from .bootstrap import main

if __name__ == "__main__":
    sys.exit(main())
