"""Shared ocu launcher: interactive with no arguments, CLI otherwise."""
import sys


def main():
    if len(sys.argv) == 1:
        from opencode_usage.menu import main as run
    else:
        from opencode_usage.core import main as run
    return run()


if __name__ == '__main__':
    main()
