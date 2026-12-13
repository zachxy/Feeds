"""Run the Feeds web app (and its background jobs): python app.py"""
import logging

from feedsapp import config, jobs
from feedsapp.web import create_app, hide_server_version

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = create_app()

if __name__ == "__main__":
    if config.env("RUN_SCHEDULER", "1") != "0":
        jobs.start()
    hide_server_version()
    app.run(host=config.env("HOST", "127.0.0.1"), port=int(config.env("PORT", "5000")),
            debug=False, use_reloader=False)
