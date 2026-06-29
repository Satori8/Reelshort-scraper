import logging
import sys
from typing import Optional


def setup_logging(level: str = "DEBUG") -> logging.Logger:
    """Configure root logger for reelspy with structured format.

    Logs to stderr (never stdout, to avoid polluting CSV output).

    Args:
        level: Logging level name (DEBUG, INFO, WARNING, ERROR)

    Returns:
        Configured root logger
    """
    logger = logging.getLogger("reelspy")
    logger.setLevel(getattr(logging, level.upper(), logging.DEBUG))

    # Avoid duplicate handlers on reconfiguration
    if logger.handlers:
        return logger

    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(getattr(logging, level.upper(), logging.DEBUG))

    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] %(name)s.%(funcName)s:%(lineno)d \u2014 %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)
    logger.addHandler(handler)

    return logger


# Module-level convenience
def get_logger(name: Optional[str] = None) -> logging.Logger:
    """Get a named child logger of the reelspy logger.

    Args:
        name: Sub-namespace (e.g., 'scraper', 'csv_writer')

    Returns:
        Child logger configured under reelspy.*
    """
    return logging.getLogger(f"reelspy.{name}" if name else "reelspy")
