# -*- coding: utf-8 -*-
"""KlyraLink entry point."""
import uvicorn

try:
    from klyralink import config
    from klyralink.log_fmt import log_startup_banner, setup_logging, uvicorn_log_config
    from klyralink.server import app
except ImportError:
    import config
    from log_fmt import log_startup_banner, setup_logging, uvicorn_log_config
    from server import app

setup_logging()

if __name__ == "__main__":
    log_startup_banner(config)
    uvicorn.run(
        app,
        host=config.HOST,
        port=config.PORT,
        log_level="info",
        access_log=False,
        log_config=uvicorn_log_config(),
        timeout_graceful_shutdown=2,
    )
