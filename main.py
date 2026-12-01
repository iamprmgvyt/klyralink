# -*- coding: utf-8 -*-
"""KlyraLink entry point."""
import logging
import uvicorn
from klyralink import config
from klyralink.server import app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

if __name__ == "__main__":
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info", access_log=False)
