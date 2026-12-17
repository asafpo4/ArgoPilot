"""Run one AgroPilot service for the UI tests, with its settings from the environment only.

Each service reads the .env file in its own folder at startup. That file belongs to the developer
(it can hold an API key, a database URL or an S3 bucket), so the UI tests never use it: this script
loads the settings with an empty env file (os.devnull) and serves the app on 127.0.0.1.
Every AWS_* variable is removed too, so registry-service has no S3 bucket and no AWS credentials.

Usage, from the service's folder and inside its uv environment:
    uv run python <path to this file> registry|weather|planner <port>
"""

import os
import sys
from pathlib import Path

for name in [name for name in os.environ if name.startswith("AWS_")]:
    del os.environ[name]

sys.path.insert(0, os.getcwd())  # the service's modules (config, main, ...)

import uvicorn  # noqa: E402

NO_ENV_FILE = Path(os.devnull)


def registry_app():
    import config

    load = config.load_settings
    # main.py calls config.load_settings() in its lifespan, so the module attribute is replaced.
    config.load_settings = lambda env_file=None: load(env_file=NO_ENV_FILE)
    import main

    return main.app


def weather_app():
    import config
    import main

    return main.create_app(config.load_settings(env_file=NO_ENV_FILE))


def planner_app():
    import config
    import main

    return main.create_app(config.load_settings(env_file=str(NO_ENV_FILE)))


APPS = {"registry": registry_app, "weather": weather_app, "planner": planner_app}


def run() -> None:
    service, port = sys.argv[1], int(sys.argv[2])
    uvicorn.run(APPS[service](), host="127.0.0.1", port=port, workers=1)


if __name__ == "__main__":
    run()
