"""Advance the agent's own decimal-odometer version, independently of Stats."""
import argparse
import re


def next_version(current):
    match = re.fullmatch(r"v?(\d+)\.([0-9])\.([0-9])", current)
    if match is None:
        raise ValueError("Use major.minor.patch with one-digit minor and patch.")
    major, minor, patch = map(int, match.groups())
    number = major * 100 + minor * 10 + patch + 1
    return f"{number // 100}.{number // 10 % 10}.{number % 10}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-version", required=True)
    args = parser.parse_args()
    try:
        print(next_version(args.from_version))
    except ValueError as exc:
        parser.error(str(exc))
