"""Entry point for the detached local llama-server process supervisor."""
from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from llama_server_supervisor import SupervisorService, supervisor_port


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True)
    args = parser.parse_args()
    data_dir = Path(args.data_dir).resolve()
    handler = RotatingFileHandler(
        data_dir / "llama-supervisor-runtime.log", maxBytes=1_000_000,
        backupCount=2, encoding="utf-8")
    logging.basicConfig(
        handlers=[handler], level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s")
    SupervisorService(data_dir).serve(supervisor_port(data_dir))


if __name__ == "__main__":
    main()
